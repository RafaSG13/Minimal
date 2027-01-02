"""Transcript widgets: tool-call blocks (with diffs and highlighted previews) and the welcome header."""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.content import Content
from textual.highlight import highlight
from textual.widget import Widget
from textual.widgets import Static

import minimal
from minimal.core.host import Host
from minimal.extensions.registry import (
    LOGO_ALIGN,
    STYLE_MODIFIERS,
    LogoSpec,
    PanelSpec,
    StyledLine,
    style_variable,
    styled_lines,
)
from minimal.providers.base import result_text
from minimal.ui.tui import theme

PREVIEW_LINES = 8
"""Most output lines shown under a tool call before the fold, when ``ui.preview_lines`` is not set."""

EXPANDED_LINES = 500
"""Most output lines shown when a tool call is expanded."""

DIFF_CONTEXT = 2
"""Unchanged lines kept around each change of an edit's diff."""

MAX_LOCATE_BYTES = 2_000_000
"""Largest file searched for the line an edit starts at."""

TAGLINE = "bare by default. yours by config."
"""Second line of the default welcome header."""


def _version() -> str:
    return minimal.__version__


# --- styled text ---------------------------------------------------------------


def tui_style(style: str) -> str:
    """A :data:`~minimal.extensions.registry.STYLES` string as Textual markup style: ``"bold muted"`` → ``"bold $muted"``;
    ``$name`` becomes the CSS variable it stands for (``$code`` → ``$md-code``) and ``#rrggbb`` stays as it is."""
    return " ".join(_tui_token(token) for token in style.split())


def _tui_token(token: str) -> str:
    if token in STYLE_MODIFIERS or token.startswith("#"):
        return token
    variable = style_variable(token[1:]) if token.startswith("$") else None
    return "$" + (variable or token.removeprefix("$").replace("_", "-"))


def to_content(line: StyledLine) -> Content:
    """One line of ``(text, style)`` pieces as Textual :class:`~textual.content.Content`."""
    return Content.assemble(*((text, tui_style(style)) if style else text for text, style in line))


def lines_content(lines: list[StyledLine]) -> Content:
    """Lines joined with newlines."""
    return Content("\n").join(to_content(line) for line in lines)


# --- tool calls ----------------------------------------------------------------


def _one_line(text: str, limit: int = 160) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def _tool_title(call: dict) -> Content:
    """The tool call's header line, without the state icon: ``$ cmd``, ``read path``, ``name {json}``."""
    name, inp = call["name"], call["input"]
    if name == "bash" and isinstance(inp.get("command"), str):
        return Content.assemble(("$ ", "$muted"), (_one_line(inp["command"]), "bold"))
    parts: list[str | tuple[str, str]] = [(name, "bold")]
    if name in ("read", "write", "edit") and isinstance(inp.get("path"), str):
        parts += [" ", (inp["path"], "$secondary")]
        if name == "read" and ("offset" in inp or "limit" in inp):
            start = inp.get("offset", 1)
            end = (
                f"{start + inp['limit'] - 1}"
                if isinstance(inp.get("limit"), int)
                else ""
            )
            parts.append((f":{start}-{end}", "$muted"))
        if name == "write" and isinstance(inp.get("content"), str):
            parts.append((f" ({len(inp['content'].splitlines())} lines)", "$muted"))
        if name == "edit" and isinstance(inp.get("edits"), list):
            parts.append((f" ({len(inp['edits'])} edits)", "$muted"))
    elif inp:
        parts += [" ", (_one_line(json.dumps(inp, ensure_ascii=False), 120), "$muted")]
    return Content.assemble(*parts)


def _edit_start_line(cwd: str | None, inp: dict) -> int | None:
    """The 1-based line of ``inp["path"]`` where the edit starts, or ``None`` if it cannot be found.

    ``old_string`` is looked for first; ``new_string`` is what a replayed (already applied) edit finds.
    """
    path = inp.get("path")
    if cwd is None or not isinstance(path, str):
        return None
    file = Path(cwd, path)
    try:
        if file.stat().st_size > MAX_LOCATE_BYTES:
            return None
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for needle in (inp["old_string"], inp["new_string"]):
        if needle and (idx := text.find(needle)) >= 0:
            return text.count("\n", 0, idx) + 1
    return None


def _diff_line(gutter: Content, sign: str, text: Content | str, style: str) -> Content:
    body = text if isinstance(text, Content) else Content.styled(text, style)
    return Content.assemble(gutter, (f"{sign} ", style), body)


def _changed_spans(a: str, b: str) -> tuple[Content, Content]:
    """``a`` as a removed line and ``b`` as an added line, their differing characters in reverse."""
    removed: list[tuple[str, str]] = []
    added: list[tuple[str, str]] = []
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    for tag, i1, i2, j1, j2 in ops:
        same = tag == "equal"
        if i2 > i1:
            removed.append((a[i1:i2], "$diff-removed" if same else "$diff-removed reverse"))
        if j2 > j1:
            added.append((b[j1:j2], "$diff-added" if same else "$diff-added reverse"))
    return Content.assemble(*removed), Content.assemble(*added)


def _edit_diff(inp: dict, start: int | None) -> list[Content]:
    """An edit's diff, one line each: changes with :data:`DIFF_CONTEXT` unchanged lines around them.

    With ``start`` (the file line where ``old_string`` begins) every line gets its line number.
    """
    old = inp["old_string"].splitlines() or [""]
    new = inp["new_string"].splitlines() or [""]
    width = len(str(start + max(len(old), len(new)))) if start is not None else 0

    def gutter(n: int) -> Content:
        return Content.styled(f"{n:>{width}} ", "$dim") if start is not None else Content("")

    lines: list[Content] = []
    ops = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    for idx, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal":
            head = DIFF_CONTEXT if idx > 0 else 0
            tail = DIFF_CONTEXT if idx < len(ops) - 1 else 0
            keep = list(range(i1, i2))
            if len(ops) > 1 and len(keep) > head + tail:
                dropped = len(keep) - head - tail
                keep = keep[:head] + [-dropped] + (keep[-tail:] if tail else [])
            for i in keep:
                if i < 0:
                    pad = " " * (width + 1) if start is not None else ""
                    lines.append(Content.styled(f"{pad}⋯ {-i} unchanged lines", "$dim"))
                else:
                    lines.append(_diff_line(gutter((start or 0) + i), " ", old[i], "$muted"))
        elif tag == "replace" and i2 - i1 == j2 - j1:
            pairs = [_changed_spans(old[i1 + k], new[j1 + k]) for k in range(i2 - i1)]
            for k, (removed, _) in enumerate(pairs):
                lines.append(_diff_line(gutter((start or 0) + i1 + k), "-", removed, "$diff-removed"))
            for k, (_, added) in enumerate(pairs):
                lines.append(_diff_line(gutter((start or 0) + j1 + k), "+", added, "$diff-added"))
        else:
            for i in range(i1, i2):
                lines.append(_diff_line(gutter((start or 0) + i), "-", old[i], "$diff-removed"))
            for j in range(j1, j2):
                lines.append(_diff_line(gutter((start or 0) + j), "+", new[j], "$diff-added"))
    return lines


def _highlighted(text: str, path: str | None) -> list[Content]:
    """``text`` syntax-highlighted for ``path``'s language, one Content per line."""
    lines = highlight(text, path=path, tab_size=4).split("\n")
    if len(lines) != text.count("\n") + 1:  # the highlighter merged or dropped lines
        return [Content(line.expandtabs(4)) for line in text.split("\n")]
    return lines


_READ_LINE = re.compile(r"(\d+)\t")


def _numbered(lines: list[str], path: str | None) -> list[Content]:
    """``read`` output (``N<TAB>text`` lines) highlighted for ``path``, with dim line numbers; other lines (notes) dim."""
    matches = [_READ_LINE.match(line) for line in lines]
    numbers = [m.group(1) for m in matches if m]
    code = iter(
        _highlighted("\n".join(line[m.end() :] for line, m in zip(lines, matches) if m), path)
        if numbers
        else []
    )
    width = max(map(len, numbers), default=0)
    return [
        Content.assemble((m.group(1).rjust(width), "$dim"), "  ", next(code, Content("")))
        if m
        else Content.styled(line.expandtabs(4), "$dim")
        for line, m in zip(lines, matches)
    ]


class ToolBlock(Static):
    """One tool call: a header line and a preview of its body, on a background that shows its state.

    The CSS classes ``-pending``, ``-success`` and ``-error`` select the background.
    A click expands a body longer than :attr:`preview_lines` (:data:`PREVIEW_LINES` unless ``ui.preview_lines`` says
    otherwise), and collapses it again.
    """

    def __init__(
        self,
        call: dict,
        cwd: str | None = None,
        render: Callable[[dict | None], list[StyledLine] | None] | None = None,
        preview_lines: int = PREVIEW_LINES,
    ) -> None:
        super().__init__(classes="tool -pending")
        self.preview_lines = preview_lines  # body lines shown before the fold
        self.call = call
        self.renderer = render  # an extension's tool renderer: render(result or None) -> lines, or None for the default
        self.icon = Content.styled(theme.RUNNING, "$warning")
        self.lines: list[Content] = []  # the body, at most EXPANDED_LINES
        self.total = 0  # body lines before the cap
        self.tail = False  # the end of the body matters most (bash output)
        self.expanded = False
        name, inp = call["name"], call["input"]
        custom = render(None) if render else None
        if custom is not None:
            self._set_lines([to_content(line) for line in custom], len)
        elif name == "edit":
            # One replacement (old_string/new_string) or several (edits): a diff for each.
            replacements = inp["edits"] if isinstance(inp.get("edits"), list) else [inp]
            diff: list[Content] = []
            for e in replacements:
                if not (isinstance(e, dict) and isinstance(e.get("old_string"), str) and isinstance(e.get("new_string"), str)):
                    continue
                if diff:
                    diff.append(Content.styled("⋯", "$dim"))
                diff += _edit_diff(e, _edit_start_line(cwd, {**e, "path": inp.get("path")}))
            if diff:
                self._set_lines(diff, len)
        elif name == "write" and isinstance(inp.get("content"), str):
            lines = inp["content"].rstrip("\n").split("\n")
            self._set_lines(_highlighted("\n".join(lines[:EXPANDED_LINES]), self._path()), len(lines))
        self.update(self._text())

    def _path(self) -> str | None:
        path = self.call["input"].get("path")
        return path if isinstance(path, str) else None

    def _set_lines(self, lines: list[Content], total: Any, tail: bool = False) -> None:
        """Keep ``lines`` as the body; ``total`` is the uncapped line count, or ``len`` to count ``lines``."""
        self.total = len(lines) if total is len else total
        self.tail = tail
        self.lines = lines[-EXPANDED_LINES:] if tail else lines[:EXPANDED_LINES]

    def finish(self, result: dict) -> None:
        """Show ``result`` (a ``tool_result`` block) and switch to the success or error state."""
        output = result_text(result["content"])  # pictures show as [image: type, N bytes], never as their data
        output = output.strip("\n")
        name = self.call["name"]
        custom = self.renderer(result) if self.renderer else None
        if result["is_error"]:
            self.icon = Content.styled(theme.ERROR, "$error")
            if custom is not None:
                self._set_lines([to_content(line) for line in custom], len)
            else:
                lines = output.expandtabs(4).splitlines()
                self._set_lines([Content.styled(line, "$error") for line in lines], len)
            self.set_classes("tool -error")
        else:
            self.icon = Content.styled(theme.SUCCESS, "$success")
            if custom is not None:
                self._set_lines([to_content(line) for line in custom], len)
            elif name == "read" and output:
                lines = output.split("\n")
                self._set_lines(_numbered(lines[:EXPANDED_LINES], self._path()), len(lines))
            elif name not in ("edit", "write") and output:
                lines = output.expandtabs(4).splitlines()
                tail = name == "bash"
                kept = lines[-EXPANDED_LINES:] if tail else lines[:EXPANDED_LINES]
                self._set_lines([Content.styled(line, "$muted") for line in kept], len(lines), tail)
            self.set_classes("tool -success")
        self.update(self._text())

    def on_click(self, event: events.Click) -> None:
        if self.total > self.preview_lines:
            self.expanded = not self.expanded
            self.update(self._text())

    def set_preview_lines(self, lines: int) -> None:
        """Show ``lines`` lines of the body before the fold from now on."""
        if lines != self.preview_lines:
            self.preview_lines = lines
            self.update(self._text())

    def _body(self) -> Content | None:
        """The body as shown: a :attr:`preview_lines` preview, or all of it when expanded."""
        if not self.lines:
            return None
        hidden = self.total - self.preview_lines
        if hidden <= 0:
            shown = list(self.lines)
        elif not self.expanded:
            if self.tail:
                note = Content.styled(f"… {hidden} earlier lines · click to expand", "$dim")
                shown = [note, *self.lines[-self.preview_lines :]]
            else:
                note = Content.styled(f"… {hidden} more lines · click to expand", "$dim")
                shown = [*self.lines[: self.preview_lines], note]
        else:
            shown = list(self.lines)
            cut = self.total - len(self.lines)
            if cut > 0:
                note = Content.styled(f"… {cut} more lines not shown", "$dim")
                shown.insert(0 if self.tail else len(shown), note)
            shown.append(Content.styled("click to collapse", "$dim"))
        return Content("\n").join(shown)

    def _text(self) -> Content:
        text = Content.assemble(self.icon, " ", _tool_title(self.call))
        body = self._body()
        return Content.assemble(text, "\n", body) if body is not None else text


class ToolDraft(Static):
    """A tool call the model is still writing: its name, the file it is about, and how much of it there is. The
    :class:`ToolBlock` of the call takes its place when it runs."""

    HEAD_CHARS = 2_000
    """How much of the input is searched for the path."""

    _PATH = re.compile(r'"path"\s*:\s*("(?:[^"\\]|\\.)*")')

    def __init__(self, name: str) -> None:
        super().__init__(classes="tool -pending")
        self.tool = name
        self.path = ""
        self.chars = 0
        self.lines = 0
        self._head = ""
        self._escape = ""  # a backslash at the end of the last chunk: its letter comes in the next one
        self.feed("")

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
        size = f"{self.lines} lines" if self.lines else f"{self.chars} characters" if self.chars else ""
        parts: list[str | tuple[str, str]] = [(theme.RUNNING, "$warning"), " ", (self.tool, "bold")]
        if self.path:
            parts += [" ", (self.path, "$secondary")]
        parts.append((f" … {size}" if size else " …", "$muted"))
        self.update(Content.assemble(*parts))


class ThinkingBlock(Static):
    """The model's reasoning: its last lines while it arrives, then one line that a click expands and collapses."""

    TAIL_CHARS = 500
    """How much of the end is shown while it streams."""

    def __init__(self, text: str = "", done: bool = False) -> None:
        super().__init__(classes="thinking")
        self.text = text
        self.done = done
        self.expanded = False
        self.update(self._view())

    def feed(self, chunk: str) -> None:
        self.text += chunk
        self.update(self._view())

    def finish(self) -> None:
        """The reasoning is complete: collapse it."""
        if not self.done:
            self.done = True
            self.update(self._view())

    def on_click(self, event: events.Click) -> None:
        if self.done:
            self.expanded = not self.expanded
            self.update(self._view())

    def _view(self) -> Content:
        text = self.text.strip()
        if not self.done:
            tail = text if len(text) <= self.TAIL_CHARS else "…" + text[-self.TAIL_CHARS :].partition(" ")[2]
            return Content.assemble(("Thinking…", "$muted"), "\n", (tail, "$dim italic"))
        mark = theme.EXPANDED if self.expanded else theme.COLLAPSED
        title = Content.assemble((f"{mark} Thinking", "$muted"), (f" · {len(text.split())} words", "$dim"))
        return Content.assemble(title, "\n", (text, "$dim italic")) if self.expanded else title


# --- extension panels ----------------------------------------------------------


def heading_content(title: str, collapsible: bool, collapsed: bool) -> Content:
    """The heading line of a titled panel or widget: ``title`` muted and bold, after a ▾/▸ when it can collapse."""
    mark = [(f"{theme.COLLAPSED if collapsed else theme.EXPANDED} ", "$muted")] if collapsible else []
    return Content.assemble(*mark, (title, "bold $muted"))


class PanelView(Static):
    """An extension panel (:meth:`~minimal.extensions.registry.Registry.register_panel`): styled lines, hidden while it returns none.

    With a heading (``title``) the first line is the title; a ``collapsible`` panel collapses to it on a click on it or
    Enter (when focused), and ``collapsed`` starts it collapsed. A panel whose ``render`` or ``live`` raises is hidden
    for the rest of the mount and reported once.
    """

    DEFAULT_CSS = """
    PanelView { height: auto; padding: 0 1; }
    #sidebar PanelView { margin-bottom: 1; }
    PanelView:focus { background: $surface; }
    """

    BINDINGS = [Binding("enter", "toggle_collapse", "Collapse or expand", show=False)]

    def __init__(
        self,
        spec: PanelSpec,
        ctx: Any,
        report: Callable[[str], Any],
        title: str | None = None,
        collapsed: bool = False,
    ) -> None:
        super().__init__()
        self.spec = spec
        self.ctx = ctx
        self.report = report
        self.failed = False
        self.heading = title or ""
        self.collapsed = collapsed and bool(self.heading)
        self.can_focus = spec.collapsible and bool(self.heading)

    def on_mount(self) -> None:
        self.display = False
        if self.spec.interval:
            self.set_interval(self.spec.interval, self.redraw)

    def refresh_state(self, ctx: Any) -> None:
        self._live({"kind": "end"})
        self.redraw()

    def refresh_live(self, ctx: Any, event: dict) -> None:
        self._live(event)
        self.redraw()

    def _live(self, event: dict) -> None:
        if self.spec.live is None or self.failed:
            return
        try:
            self.spec.live(self.ctx, event)
        except Exception as e:
            self._fail(e)

    def redraw(self) -> None:
        if self.failed:
            return
        try:
            lines = styled_lines(self.spec.render(self.ctx))
        except Exception as e:
            self._fail(e)
            return
        if not lines:
            self.display = False
            return
        parts: list[Content] = []
        if self.heading:
            parts.append(heading_content(self.heading, self.can_focus, self.collapsed))
        if not self.collapsed:
            parts.append(lines_content(lines))
        self.update(Content("\n").join(parts))
        self.display = True

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "toggle_collapse":
            return self.can_focus
        return True

    def action_toggle_collapse(self) -> None:
        """Collapse the panel to its heading, or expand it again."""
        if self.can_focus:
            self.collapsed = not self.collapsed
            self.redraw()

    def on_click(self, event: events.Click) -> None:
        if self.can_focus and event.y == 0:
            self.action_toggle_collapse()

    def _fail(self, error: Exception) -> None:
        self.failed = True
        self.display = False
        self.report(f"[extension] panel {self.spec.name}: {error}")


class SectionHeading(Static):
    """The heading of a :class:`Section`: a click or Enter (when focused) collapses or expands it."""

    DEFAULT_CSS = """
    SectionHeading { height: 1; padding: 0 1; }
    SectionHeading:focus { background: $surface; }
    """

    BINDINGS = [Binding("enter", "toggle_section", "Collapse or expand", show=False)]

    def __init__(self, section: Section) -> None:
        super().__init__(classes="heading")
        self.section = section
        self.can_focus = section.collapsible

    def on_click(self) -> None:
        self.action_toggle_section()

    def action_toggle_section(self) -> None:
        self.section.toggle()


class Section(Vertical):
    """An extension widget under a heading (``register_widget(..., title=...)``): the widget, which a ``collapsible``
    section hides when collapsed, leaving the heading."""

    DEFAULT_CSS = """
    Section { height: auto; }
    #sidebar Section { margin-bottom: 1; }
    """

    def __init__(self, inner: Widget, heading: str, collapsible: bool, collapsed: bool) -> None:
        super().__init__()
        self.inner = inner
        self.heading = heading
        self.collapsible = collapsible
        self.collapsed = collapsed and bool(heading)

    def compose(self) -> ComposeResult:
        yield SectionHeading(self)
        yield self.inner

    def on_mount(self) -> None:
        self.draw()

    def draw(self) -> None:
        self.query_one(SectionHeading).update(heading_content(self.heading, self.collapsible, self.collapsed))
        self.inner.display = not self.collapsed

    def toggle(self) -> None:
        if self.collapsible:
            self.collapsed = not self.collapsed
            self.draw()


# --- chrome --------------------------------------------------------------------


def logo_content(spec: LogoSpec) -> Content:
    """``spec``'s pixel art as text: each terminal row draws two pixel rows with half blocks."""
    rows = list(spec.art)
    if len(rows) % 2:
        rows.append("." * len(rows[0]))
    lines = []
    for top_row, bottom_row in zip(rows[0::2], rows[1::2]):
        parts: list[str | tuple[str, str]] = []
        for t, b in zip(top_row, bottom_row):
            top, bottom = spec.colors.get(t), spec.colors.get(b)
            if top is None:
                parts.append(" " if bottom is None else (theme.LOWER_HALF, bottom))
            elif bottom is None:
                parts.append((theme.UPPER_HALF, top))
            elif top == bottom:
                parts.append((theme.FULL_BLOCK, top))
            else:
                parts.append((theme.UPPER_HALF, f"{top} on {bottom}"))
        lines.append(Content.assemble(*parts))
    return Content("\n").join(lines)


def _wordmark() -> Content:
    """The default welcome header (no extension logo): the spaced name between two nodes, then the tagline and version."""
    parts: list[str | tuple[str, str]] = [
        (theme.HEADER_NODE, "$muted"),
        "  ",
        ("m i n i m a l", "bold $accent"),
        " ",
        (theme.CURSOR, "$accent"),
        "  ",
        (theme.HEADER_NODE, "$muted"),
        "\n",
        " " * (len(theme.HEADER_NODE) + 2),
        (TAGLINE, "$muted"),
    ]
    if _version():
        parts.append((f" v{_version()}", "$dim"))
    return Content.assemble(*parts)


def _header(logo: LogoSpec | None) -> Content:
    """The header text under an extension logo: the version (the wordmark shows its own)."""
    parts: list[str | tuple[str, str]] = []
    if logo is not None and _version():
        parts += [(f"v{_version()}", "$dim"), "\n"]
    return Content.assemble(*parts)


class Header(Vertical):
    """The welcome block at the top of the transcript: the extension logo or the default wordmark, aligned as the logo asks (left without one), then the header text."""

    def __init__(self, host: Host) -> None:
        super().__init__()
        self.host = host

    def compose(self) -> ComposeResult:
        logo = self.host.logo
        align = logo.align if logo is not None else "left"
        for value in LOGO_ALIGN:
            self.set_class(value == align, f"-align-{value}")
        if logo is not None:
            yield Static(logo_content(logo), classes="logo")
        else:
            yield Static(_wordmark(), classes="wordmark")
        yield Static(_header(logo), classes="info")
