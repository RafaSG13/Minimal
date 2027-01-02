"""The messages between minimal and its terminal interface.

The interface is a separate program (``ui/`` in the repository, TypeScript) that :mod:`minimal.ui.launch` starts as a
child process. The two exchange JSON objects, one per line, over a socket; ``type`` says which one it is. minimal decides
and keeps all the state; the interface draws what it is told and reports what the user did. Nothing waits for an answer
in the protocol itself: a dialog is opened with an ``id`` and its answer comes back later with the same ``id``.

This module is the only definition of the messages. ``scripts/gen_protocol.py`` writes ``ui/src/protocol.gen.ts`` from
it, and ``tests/test_protocol.py`` fails when that file is out of date. Any change here bumps :data:`VERSION`: the two
programs are released separately and refuse to talk if it differs.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

VERSION = 1
"""Version of the messages; the interface sends its own in :class:`Ready`."""

FD_VARIABLE = "MINIMAL_UI_FD"
"""Environment variable that tells the interface which file descriptor the socket is."""

Styled = list[tuple[str, str]]
"""One line of ``(text, style)`` pieces. A style is ``""`` or space-separated tokens: ``bold``, ``italic``,
``underline``, ``reverse``, ``#rrggbb`` or a key of :attr:`Theme.colors`."""


# --- transcript -----------------------------------------------------------------


class UserBlock(TypedDict):
    """A message of the user's. ``notes`` say what was attached to it."""

    kind: Literal["user"]
    id: int
    text: str
    notes: list[str]
    steered: bool


class TextBlock(TypedDict):
    """Text of the model, as Markdown. More may come with :class:`BlockAppend` until :class:`BlockDone`."""

    kind: Literal["text"]
    id: int
    text: str
    done: bool


class ThinkingBlock(TypedDict):
    """The model's reasoning. More may come with :class:`BlockAppend` until :class:`BlockDone`."""

    kind: Literal["thinking"]
    id: int
    text: str
    done: bool


class DiffBody(TypedDict):
    """A unified diff. ``numbers``: whether its line numbers are those of the file. ``total`` counts the lines before
    the cut, without headers."""

    kind: Literal["diff"]
    diff: str
    path: str
    numbers: bool
    total: int


class CodeBody(TypedDict):
    """Source of the file ``path``, whose first line is number ``start``. ``total`` counts the lines before the cut."""

    kind: Literal["code"]
    text: str
    path: str
    start: int
    total: int
    note: NotRequired[str]
    """What the tool said after the source."""


class DrawnBody(TypedDict):
    """What an extension drew for a tool call, other than lines."""

    kind: Literal["drawn"]
    node: Node


class LinesBody(TypedDict):
    """Styled lines. ``tail``: the end matters most, so a preview shows that. ``total`` counts them before the cut."""

    kind: Literal["lines"]
    lines: list[Styled]
    tail: bool
    total: int


class ToolBlock(TypedDict):
    """A tool call. ``writing``: the model is still writing its input, and the call may never run."""

    kind: Literal["tool"]
    id: int
    name: str
    title: Styled
    state: Literal["writing", "running", "ok", "error"]
    body: DiffBody | CodeBody | LinesBody | DrawnBody | None
    quiet: NotRequired[bool]
    """One line until the user opens it: a call that only looked."""


class OutputBlock(TypedDict):
    """Plain text: what a command or an extension printed, a warning or an error."""

    kind: Literal["output", "warning", "error"]
    id: int
    text: str


Block = UserBlock | TextBlock | ThinkingBlock | ToolBlock | OutputBlock


# --- minimal to the interface ---------------------------------------------------


class Theme(TypedDict):
    """The colour theme: ``colors`` has every name of ``THEME_COLORS`` plus ``background``, ``foreground`` and
    ``accent``, as ``#rrggbb``."""

    type: Literal["theme"]
    name: str
    dark: bool
    colors: dict[str, str]


class Header(TypedDict):
    """The top of the transcript. ``logo``: rows of ``(character, colour, background)`` cells, ``""`` for no colour;
    ``None`` for the wordmark."""

    type: Literal["header"]
    version: str
    logo: list[list[tuple[str, str, str]]] | None
    align: Literal["left", "center", "right"]


class KeyBinding(TypedDict):
    """A key and what :class:`Key` sends for it. ``idle``: it does nothing while something runs."""

    key: str
    id: str
    idle: bool


class Placement(TypedDict):
    """A panel and where it goes. Its content comes in :class:`Panel`."""

    name: str
    title: str
    collapsible: bool
    collapsed: bool
    height: int | None


class Layout(TypedDict):
    """The user's ``ui.*`` settings and the panels of each area, in order. Areas: ``top``, ``bottom``, ``left``,
    ``sidebar``, ``footer``."""

    type: Literal["layout"]
    areas: dict[str, list[Placement]]
    sidebar: Literal["right", "left", "hidden"]
    sidebar_width: int | None
    compact: bool
    prompt_glyph: str
    placeholder: str
    composer_lines: int
    preview_lines: int
    keys: list[KeyBinding]


class LinesNode(TypedDict):
    kind: Literal["lines"]
    lines: list[Styled]


class ProgressNode(TypedDict):
    """A bar filled to ``value``, 0 to 1."""

    kind: Literal["progress"]
    value: float
    label: str
    style: str


class ChartNode(TypedDict):
    kind: Literal["chart"]
    values: list[float]
    label: str
    style: str


class TableNode(TypedDict):
    kind: Literal["table"]
    rows: list[list[Styled]]
    header: bool


class ButtonNode(TypedDict):
    """A click sends :class:`Action` with ``action``."""

    kind: Literal["button"]
    label: str
    action: str


class GridNode(TypedDict):
    """Short cells in rows of ``columns``. A click sends :class:`Action` with the cell's index; ``None``: nothing."""

    kind: Literal["grid"]
    cells: list[Styled]
    columns: int
    action: str | None


class MarkdownNode(TypedDict):
    kind: Literal["markdown"]
    text: str


class ComponentNode(TypedDict):
    """What the ``ui.tsx`` of ``extension`` exports as ``name``, with ``props``. What it sends is an :class:`Action`."""

    kind: Literal["component"]
    extension: str
    name: str
    props: dict[str, Any]
    action: str | None


class BoxNode(TypedDict):
    kind: Literal["row", "column"]
    children: list[Node]


Node = (
    LinesNode
    | ProgressNode
    | ChartNode
    | TableNode
    | ButtonNode
    | GridNode
    | MarkdownNode
    | CodeBody
    | DiffBody
    | ComponentNode
    | BoxNode
)
"""What a panel is made of."""


class Module(TypedDict):
    """The ``ui.tsx`` of an extension: a copy at ``path`` that changes name when it changes."""

    id: str
    path: str


class Interfaces(TypedDict):
    """Every ``ui.tsx`` there is to load."""

    type: Literal["interfaces"]
    modules: list[Module]


class Panel(TypedDict):
    """What the panel ``name`` shows now; ``None`` hides it."""

    type: Literal["panel"]
    name: str
    content: Node | None


class Status(TypedDict):
    """The status line: the segments of each side, in order."""

    type: Literal["status"]
    left: list[Styled]
    right: list[Styled]


class Activity(TypedDict):
    """What is running. ``elapsed``: seconds since it started. ``queued``: messages waiting to be sent."""

    type: Literal["activity"]
    busy: bool
    turn: bool
    interrupting: bool
    elapsed: float
    progress: str | None
    queued: list[str]


class TranscriptReset(TypedDict):
    """Replace the whole transcript (another session, or a history cut short)."""

    type: Literal["transcript.reset"]
    blocks: list[Block]


class BlockPut(TypedDict):
    """Add ``block`` at the end, or replace the one with its id."""

    type: Literal["block.put"]
    block: Block


class BlockAppend(TypedDict):
    """Add ``text`` to a text, thinking or output block."""

    type: Literal["block.append"]
    id: int
    text: str


class BlockParts(TypedDict):
    """A finished text block with some of its parts drawn by extensions: Markdown, or what to show instead of it.
    ``None``: all of it is Markdown again."""

    type: Literal["block.parts"]
    id: int
    parts: list[str | list[Styled] | Node] | None


class BlockDone(TypedDict):
    """A text or thinking block is complete."""

    type: Literal["block.done"]
    id: int


class BlockDrop(TypedDict):
    """Take a block away."""

    type: Literal["block.drop"]
    id: int


class Marks(TypedDict):
    """The marked blocks, as ``(block id, label)``."""

    type: Literal["marks"]
    marks: list[tuple[int, str]]


class ScrollTo(TypedDict):
    """Put a block at the top of the view and stop following the end."""

    type: Literal["scroll.to"]
    id: int


class Option(TypedDict):
    """A row of a dialog. ``swatch``: colours to show before it."""

    value: str
    label: str
    detail: NotRequired[str]
    checked: NotRequired[bool]
    swatch: NotRequired[list[str]]


class DialogOpen(TypedDict):
    """Ask the user something. What ``value`` :class:`DialogAnswer` carries, by ``kind`` (``None`` cancels):

    ``ask``: a bool. ``permission``: ``once``, ``session``, ``always`` or ``deny``. ``choose`` and ``pick``: an option's
    value. ``choose_many``: a list of values. ``text``: a string. ``overlay``: nothing; it shows ``lines``.
    ``view``: what it was closed with; it shows the panel ``panel`` in the whole screen.
    """

    type: Literal["dialog.open"]
    id: int
    kind: Literal["ask", "permission", "choose", "choose_many", "text", "pick", "overlay", "view"]
    title: str
    options: NotRequired[list[Option]]
    filter: NotRequired[bool]
    """Whether typing filters the options; if it is missing, only in ``pick``."""
    follow: NotRequired[bool]
    """Report the highlighted row with :class:`DialogHighlight`."""
    lines: NotRequired[list[Styled]]
    panel: NotRequired[str]
    rule: NotRequired[str | None]
    saved_in: NotRequired[str | None]


class DialogPreview(TypedDict):
    """Text to show beside the options, about the row ``value``."""

    type: Literal["dialog.preview"]
    id: int
    value: str
    text: str


class DialogClose(TypedDict):
    """Close a dialog nobody answered in time."""

    type: Literal["dialog.close"]
    id: int


class Notice(TypedDict):
    """A short message that goes away by itself."""

    type: Literal["notice"]
    text: str
    kind: Literal["info", "warning", "error"]


class Draft(TypedDict):
    """Change the prompt: ``replace`` it, ``append`` to it, or ``insert`` at the cursor."""

    type: Literal["draft"]
    text: str
    how: Literal["replace", "append", "insert"]


class History(TypedDict):
    """The project's prompt history, oldest first."""

    type: Literal["history"]
    entries: list[str]


class Completions(TypedDict):
    """The answer to :class:`Complete` ``id``: ``items`` replace the text from ``start`` to ``end``. ``ghost`` is the rest
    of a command's name."""

    type: Literal["completions"]
    id: int
    kind: Literal["command", "mention", "args", "none"]
    items: list[str]
    notes: list[str]
    start: int
    end: int
    ghost: str


class Suspend(TypedDict):
    """Give the terminal back and answer :class:`Suspended`: minimal needs it."""

    type: Literal["suspend"]


class Resume(TypedDict):
    type: Literal["resume"]


class TerminalWrite(TypedDict):
    """Escape sequences to write to the terminal between two frames."""

    type: Literal["terminal.write"]
    data: str


class Copy(TypedDict):
    """Put ``text`` on the clipboard through the terminal."""

    type: Literal["copy"]
    text: str


class Exit(TypedDict):
    type: Literal["exit"]


ToInterface = (
    Theme
    | Header
    | Layout
    | Interfaces
    | Panel
    | Status
    | Activity
    | TranscriptReset
    | BlockPut
    | BlockAppend
    | BlockDone
    | BlockParts
    | BlockDrop
    | Marks
    | ScrollTo
    | DialogOpen
    | DialogPreview
    | DialogClose
    | Notice
    | Draft
    | History
    | Completions
    | Suspend
    | Resume
    | TerminalWrite
    | Copy
    | Exit
)
"""Every message minimal sends."""


# --- the interface to minimal ---------------------------------------------------


class Ready(TypedDict):
    """The interface is up and can draw. Its first message."""

    type: Literal["ready"]
    version: int


class Submit(TypedDict):
    """The user pressed Enter."""

    type: Literal["submit"]
    text: str


class DraftChanged(TypedDict):
    """The prompt's text now."""

    type: Literal["draft.changed"]
    text: str


class Complete(TypedDict):
    """Ask what completes ``text`` with the cursor at ``cursor`` (a character index)."""

    type: Literal["complete"]
    id: int
    text: str
    cursor: int


class Key(TypedDict):
    """The user pressed a key of :attr:`Layout.keys`."""

    type: Literal["key"]
    id: str


class Problem(TypedDict):
    """The ``ui.tsx`` of an extension could not be loaded or drawn."""

    type: Literal["problem"]
    text: str


class Width(TypedDict):
    """The columns a text block has, at the start and when they change."""

    type: Literal["width"]
    columns: int


class Action(TypedDict):
    """The user clicked something in the panel ``panel``."""

    type: Literal["action"]
    panel: str
    action: str
    value: Any


class DialogAnswer(TypedDict):
    type: Literal["dialog.answer"]
    id: int
    value: Any


class DialogHighlight(TypedDict):
    type: Literal["dialog.highlight"]
    id: int
    value: str


class Paste(TypedDict):
    """Attach a picture: the file ``text`` is the path of, or the one on the clipboard for ``None``. If there is none, the
    text comes back as a :class:`Draft`."""

    type: Literal["paste"]
    text: str | None


class Focus(TypedDict):
    """The terminal window gained or lost the focus."""

    type: Literal["focus"]
    focused: bool


class Suspended(TypedDict):
    type: Literal["suspended"]


class Quit(TypedDict):
    type: Literal["quit"]


FromInterface = Ready | Submit | DraftChanged | Complete | Key | Width | Problem | Action | DialogAnswer | DialogHighlight | Paste | Focus | Suspended | Quit
"""Every message the interface sends."""
