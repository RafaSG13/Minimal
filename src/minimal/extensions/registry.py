"""The registry: the one place where tools, slash commands, model providers,
system-prompt additions, event handlers, UI widgets, status-line segments, UI
colour themes and the header logo are collected.

Built-in tools, built-in providers and extensions register through it (extensions
through their :class:`~minimal.extensions.facade.Extension`). The agent loop and
the terminal UI read from it. ``ctx`` below is the
:class:`~minimal.core.context.Context`.

Events (:data:`EVENTS`) and their payloads. Every loop that talks to the model (the user's turn and each
agent a tool starts with ``ctx.run_agent``) has an ``agent_id`` (``"main"`` for the user's turn) and a ``parent_id``
(``None`` for the user's turn, else the id of the agent whose tool started it); events fired by a loop carry both:

    ``tool_call``    ``{name, input, ctx, agent_id, parent_id}``
        Fired before a tool runs. A handler may return
        ``{"block": True, "reason": str}`` to veto the call. A handler
        that raises also blocks the call: a guard that crashed did not approve it.
    ``tool_result``  ``{name, input, output, is_error, ctx, agent_id, parent_id}``
        Fired after a tool runs, with its whole output. A handler may return
        ``{"output": str}`` to rewrite what the model sees (clipped afterwards).
    ``turn_end``     ``{messages, ctx, nested, agent_id, parent_id}``
        Fired when the model finishes answering without further tool calls.
        ``messages`` is the history of the loop that ended; ``nested`` is true
        when that loop ran inside a tool (a subagent), whose ``messages`` are
        not ``ctx.messages``. A handler that is slow (compaction) should call
        ``ctx.check_cancelled()``, which raises :class:`TurnInterrupted` when the user interrupted.
    ``session_start``  ``{ctx, resumed}``
        Fired once per process when the UI is up; ``resumed`` is true if the
        session already had messages. A reload does not fire it again.
    ``session_switch`` ``{ctx, old_id, new_id}``
        Fired when ``/new``, ``/resume`` or ``ctx.new_session`` replace the
        session, after the old one is saved.
    ``turn_start``   ``{ctx, text}``
        Fired when the user sends a message, before it enters the history. The
        last ``{"text": str}`` with a non-empty string rewrites the message.
    ``before_request`` ``{ctx, messages, system, tools, options, nested, agent_id, parent_id}``
        Fired before each model request. ``{"messages": list}``, ``{"system": str}``
        and ``{"tools": list}`` (combined by key, the last wins) are sent instead,
        for that request only: the history does not change; ``{"options": dict}``
        is merged into the request options (``max_tokens``, ``temperature``).
        Handlers must not mutate what they receive; they return copies.
    ``after_response`` ``{ctx, reply, usage, nested, agent_id, parent_id, model, provider, source}``
        Fired after each reply is appended to the history. Results are ignored. ``model`` and ``provider`` (API 2.4) are
        the model and provider's name that answered (after any ``provider_error`` switch). ``source`` (API 2.4) is
        ``"loop"`` for a reply of an agent loop, or ``"complete"`` for one of ``ctx.complete`` /
        ``ctx.complete_text``, which is not added to any history: a handler that reads the history should skip it, one
        that adds up ``usage`` (a cost budget) wants both.
    ``shutdown``     ``{ctx}``
        Fired when minimal exits.
    ``provider_error`` ``{ctx, error, attempt, provider, model, nested, agent_id, parent_id}``
        Fired when a model request of a loop fails (``attempt`` counts the failures
        of that request, from 1). The first result with ``{"retry_after": seconds}``
        or ``{"provider": name, "model": name}`` decides: switch provider if asked,
        wait, and send the request again. No such result: a transient error is retried on the same
        provider and model up to ``retry.max_attempts`` times, any other error propagates.
        Text already streamed before the failure stays shown.
    ``agent_start``  ``{ctx, agent_id, parent_id, name, prompt}``
        Fired when an agent loop begins: the user's turn (``name`` ``"main"``, ``prompt`` the user's
        message, after ``turn_start``) or a nested agent (``ctx.run_agent``). Results are ignored.
    ``agent_end``    ``{ctx, agent_id, parent_id, name, status, text, usage, error}``
        Fired when that loop ends, after its ``turn_end`` if it had one and before the result goes back
        to the caller. ``status`` is ``"done"``, ``"interrupted"``, ``"error"`` or ``"max_turns"``;
        ``text`` the text of its last reply; ``usage`` the :class:`~minimal.providers.base.Usage` summed over
        the loop's replies; ``error`` the message if it failed, else ``None``. Results are ignored.
    ``mode_change``  ``{ctx, old, new}``
        Fired when the current mode changes (``ctx.set_mode``, ``/mode``, a reload that lost the mode).
        ``old`` and ``new`` are mode names or ``None`` (no mode). Results are ignored.
    ``theme_change`` ``{ctx, name, dark}``
        Fired after the terminal UI's colour theme changed (``/theme``, the ``Ctrl+P`` theme picker, or a reload that
        switched it); ``name`` and ``dark`` are the new theme's (``ctx.theme`` has its colours). Not fired for the theme
        the UI starts with. A frontend without themes never fires it. API 2.3. Results are ignored.
    ``notify``       ``{ctx, text, kind, source}``
        Fired before a notice is shown (``ctx.notify``, and minimal's own notices): ``kind`` is ``"info"``,
        ``"warning"`` or ``"error"``, ``source`` is ``"extension"`` for ``ctx.notify`` or ``"core"`` for minimal's.
        A handler that notifies again only shows that notice. API 2.4. Results are ignored.
"""

from __future__ import annotations

import re
import sys
import types
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from minimal import config
from minimal.providers.base import Provider, ProviderSpec

if TYPE_CHECKING:
    from minimal.core.context import Context

ToolRun = Callable[[dict, Any], Any]
"""Tool implementation: ``run(input, ctx) -> str``. Raise to report an error. It may return a list of ``text`` and
``image`` blocks instead of a string (see :func:`~minimal.providers.base.image_block`): the model then sees the picture too (API 2.3)."""

CommandRun = Callable[[str, Any], Any]
"""Slash-command implementation: ``run(args, ctx)``."""

CommandComplete = Callable[[str, Any], list[str]]
"""Slash-command argument completion: ``complete(args, ctx)`` returns candidates for the text typed after ``/name ``."""

EventHandler = Callable[[dict], Any]
"""Event handler: ``handler(payload) -> dict | None``."""


class TurnInterrupted(Exception):
    """The user interrupted the turn in progress (``ctx.cancelled`` was set).

    Raised by :func:`~minimal.core.agent.run_agent`, and by an event handler to abort the turn;
    :meth:`Registry.emit` lets it through instead of reporting it like other handler errors.
    """


EVENTS = (
    "tool_call",
    "tool_result",
    "turn_end",
    "session_start",
    "session_switch",
    "turn_start",
    "before_request",
    "after_response",
    "shutdown",
    "provider_error",
    "agent_start",
    "agent_end",
    "mode_change",
    "theme_change",
    "notify",
)
"""Events an extension can subscribe to with ``on``."""

WIDGET_AREAS = config.UI_AREAS
"""Where an extension widget or panel can be placed in the terminal UI: above the transcript (``top``), below it
(``bottom``), in the ``sidebar`` (on the right unless ``ui.sidebar`` says otherwise), in a sidebar on the ``left``,
or under the status line (``footer``)."""


def check_event(event: str) -> None:
    """Raise ``ValueError`` unless ``event`` is one of :data:`EVENTS`."""
    if event not in EVENTS:
        raise ValueError(f"unknown event {event!r}; use one of {', '.join(EVENTS)}")


STATUS_SIDES = config.UI_STATUS_SIDES
"""Where an extension status-line segment can be placed."""

THEME_COLORS = (
    "surface",
    "panel",
    "secondary",
    "success",
    "warning",
    "error",
    "muted",
    "dim",
    "border",
    "focus",
    "user_bg",
    "pending_bg",
    "success_bg",
    "error_bg",
    "code",
    "model",
    "path",
    "status_bg",
    "git_clean",
    "git_dirty",
    "selection",
    "diff_added",
    "diff_removed",
)
"""Optional colours of :meth:`Registry.register_theme`; the terminal UI derives any left out."""

STYLE_COLORS = ("foreground", "accent", "secondary", "success", "warning", "error", "muted", "dim", "diff_added", "diff_removed")
STYLE_MODIFIERS = ("bold", "italic", "underline", "reverse")
STYLES = STYLE_COLORS + STYLE_MODIFIERS
"""Names a style string may combine, space-separated: ``"bold muted"``. ``""`` is the default style.

API 2.3 widened it: a piece may also be ``$name`` (a theme colour such as ``$code``, ``$model``, ``$git_dirty`` or a CSS
variable of the terminal UI such as ``$border-muted``, ``$accent``; see :data:`CSS_VARIABLES`) or ``#rrggbb``, combined
with the modifiers: ``"bold $code"``, ``"#ff8800 underline"``."""

CSS_VARIABLES = {
    "surface": "surface",
    "panel": "panel",
    "secondary": "secondary",
    "success": "success",
    "warning": "warning",
    "error": "error",
    "muted": "muted",
    "dim": "dim",
    "border": "border-muted",
    "focus": "border-blue",
    "user_bg": "user-message-bg",
    "pending_bg": "tool-pending-bg",
    "success_bg": "tool-success-bg",
    "error_bg": "tool-error-bg",
    "code": "md-code",
    "model": "status-model",
    "path": "status-path",
    "status_bg": "status-bg",
    "git_clean": "status-git-clean",
    "git_dirty": "status-git-dirty",
    "selection": "input-selection-background",
    "diff_added": "diff-added",
    "diff_removed": "diff-removed",
    "background": "background",
    "foreground": "foreground",
    "accent": "accent",
}
"""The CSS variable the terminal UI defines for each theme colour (:data:`THEME_COLORS`, ``background``,
``foreground`` and ``accent``): ``code`` is ``$md-code``, ``border`` is ``$border-muted``. API 2.3."""

EXTRA_VARIABLES = ("primary", "border-accent", "modal-overlay")
"""CSS variables of the terminal UI that are no theme colour of their own but may be named in styled text. API 2.3."""


def style_variable(name: str) -> str | None:
    """The CSS variable ``$name`` stands for in styled text (``name`` without the ``$``), or ``None`` if it is none.

    ``name`` is a theme colour (``code``, ``git_dirty``; ``-`` for ``_`` is fine) or a CSS variable the terminal UI
    defines (``md-code``, ``border-muted``, ``user-message-bg``, ``primary``, …). API 2.3."""
    key = name.replace("-", "_")
    if key in CSS_VARIABLES:
        return CSS_VARIABLES[key]
    if name in CSS_VARIABLES.values() or name in EXTRA_VARIABLES:
        return name
    return None


def valid_style_token(token: str) -> bool:
    """Whether ``token`` is one piece of a style string: a name of :data:`STYLES`, ``$name`` or ``#rrggbb``."""
    if token in STYLES:
        return True
    if token.startswith("$"):
        return style_variable(token[1:]) is not None
    return _HEX_COLOR.fullmatch(token) is not None


StyledLine = list[tuple[str, str]]
"""One line of styled text: ``(text, style)`` pieces."""


def _piece(piece: Any) -> tuple[str, str]:
    if isinstance(piece, str):
        return (piece, "")
    if isinstance(piece, tuple) and len(piece) == 2 and isinstance(piece[0], str) and isinstance(piece[1], str):
        for token in piece[1].split():
            if not valid_style_token(token):
                raise ValueError(f"unknown style {token!r}; use names from STYLES, $name or #rrggbb")
        return piece
    raise ValueError(f"expected text, (text, style) or a list of them; got {type(piece).__name__}")


def styled_line(value: Any) -> StyledLine:
    """Normalise a ``str``, a ``(text, style)`` tuple or a list of those pieces to ``(text, style)`` pieces.

    Raises:
        ValueError: for anything else or a style token not in :data:`STYLES`.
    """
    if isinstance(value, list):
        return [_piece(piece) for piece in value]
    return [_piece(value)]


def styled_lines(value: Any) -> list[StyledLine] | None:
    """Normalise what a panel or renderer returns: ``None``, a ``str`` (one line per ``"\\n"``) or a list of lines.

    Raises:
        ValueError: for anything else or an invalid line (see :func:`styled_line`).
    """
    if value is None:
        return None
    if isinstance(value, str):
        return [[(line, "")] for line in value.split("\n")]
    if isinstance(value, list):
        return [styled_line(line) for line in value]
    raise ValueError(f"expected text or a list of lines; got {type(value).__name__}")


_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")

LOGO_TRANSPARENT = " ."
"""Pixel characters of :meth:`Registry.register_logo` art that are not drawn."""

LOGO_ALIGN = ("left", "center", "right")
"""Values of :meth:`Registry.register_logo`'s ``align``."""

_THEME_VARIABLE = re.compile(r"\$[a-z][a-z0-9-]*")


@dataclass
class Tool:
    """A tool the model can call.

    Attributes:
        name: Unique name the model uses to call the tool.
        description: Tells the model what the tool does and when to use it.
        input_schema: JSON schema of the ``input`` object.
        run: Implementation, called as ``run(input, ctx)``.
        confirm: Ask the user before running (tools with side effects): ``True``,
            or ``confirm(input, ctx) -> bool`` deciding per call.
        subject_key: The ``input`` field that permission rules ``name(pattern)``
            match (``command`` for ``bash``, ``path`` for the file tools); ``None``
            lets only bare ``name`` rules match the tool.
        read_only: The tool changes nothing and is safe to run next to other calls (API 2.3). When one model reply calls
            several tools, a run of consecutive calls to ``read_only`` tools runs concurrently (at most ``tools.max_parallel``
            at once, default 4); any other call runs alone, in order. ``run`` must then be thread-safe. Not to be
            confused with a mode's ``read_only``, which blocks tools that ask for confirmation. API 2.4: may also be
            ``read_only(input, ctx) -> bool``, asked once per call when the reply's calls are scheduled (a ``gh`` tool
            that only reads for ``pr view``); a call whose evaluation raises counts as not read-only.
    """

    name: str
    description: str
    input_schema: dict
    run: ToolRun
    confirm: bool | Callable[[dict, Any], bool] = False
    subject_key: str | None = None
    read_only: bool | Callable[[dict, Any], bool] = False


@dataclass
class Command:
    """A slash command such as ``/stats``.

    Attributes:
        run: Implementation, called as ``run(args, ctx)`` where ``args`` is
            the text after the command name.
        description: One-line summary shown by ``/help``.
        terminal: Needs the real terminal (the TUI suspends itself while it runs).
        builtin: One of minimal's own commands (:meth:`Registry.register_builtin_command`).
        complete: Completes the argument text, called as ``complete(args, ctx)`` (see :data:`CommandComplete`); API 2.3.
    """

    run: CommandRun
    description: str = ""
    terminal: bool = False
    builtin: bool = False
    complete: CommandComplete | None = None


@dataclass
class WidgetSpec:
    """A visual component an extension adds to the terminal UI.

    Attributes:
        name: Unique name; registering the same name again replaces it.
        create: Called as ``create(ctx)`` with the :class:`~minimal.core.context.Context`;
            returns a ``textual.widget.Widget``.
        area: One of :data:`WIDGET_AREAS`.
        order: The widgets and panels of an area go by ``order``, lower first (API 2.3).
        title: A heading line drawn above the widget (API 2.3); ``None`` for none. ``ui.widgets.<name>.title`` overrides it.
        collapsible: A click or Enter on the heading collapses the widget to it (API 2.3); needs a title.
    """

    name: str
    create: Callable[[Any], Any]
    area: str = "sidebar"
    order: int = 0
    title: str | None = None
    collapsible: bool = False


@dataclass
class PanelSpec:
    """A panel of styled text lines an extension adds (see :meth:`Registry.register_panel`).

    Attributes:
        name: Unique name; registering the same name again replaces it.
        render: Called as ``render(ctx)``; returns ``None`` (hidden), a ``str`` or a list of lines.
        area: One of :data:`WIDGET_AREAS`.
        live: Called as ``live(ctx, event)`` on turn and tool events, or ``None``.
        interval: Seconds between redraws; ``0`` for none.
        order: The widgets and panels of an area go by ``order``, lower first (API 2.3).
        title: A heading line drawn above the panel's lines (API 2.3); ``None`` for none. ``ui.widgets.<name>.title``
            overrides it, ``""`` hides it.
        collapsible: A click or Enter on the heading collapses the panel to it (API 2.3); needs a title.
    """

    name: str
    render: Callable[[Any], Any]
    area: str = "sidebar"
    live: Callable[[Any, dict], Any] | None = None
    interval: float = 0.0
    order: int = 0
    title: str | None = None
    collapsible: bool = False


@dataclass
class RendererSpec:
    """A renderer of one kind of transcript block (see :meth:`Registry.register_renderer`).

    Attributes:
        kind: ``"fence:<language>"``, ``"blockquote:alert"`` or ``"tool:<name>"``.
        render: Called as ``render(ctx, block)``; returns ``None`` (default drawing), a ``str`` or a list of lines.
    """

    kind: str
    render: Callable[[Any, dict], Any]


RENDERER_KIND = re.compile(r"fence:[a-z0-9_+-]+|blockquote:alert|tool:[A-Za-z0-9_.-]+")
"""The forms of :meth:`Registry.register_renderer`'s ``kind``; always ``fullmatch``."""


@dataclass
class StatusSpec:
    """A segment an extension adds to the terminal UI's status line (see :meth:`Registry.register_status`).

    Attributes:
        name: Unique name; registering the same name again replaces it.
        render: Called as ``render(ctx)`` with the :class:`~minimal.core.context.Context`; returns
            ``None`` (no segment this time), a ``str``, a ``(text, style)`` tuple or a list of those
            pieces (the terminal UI also accepts a ``textual.content.Content``).
        side: ``"left"`` (after the git branch) or ``"right"`` (before the model).
        order: Segments of a side go by ``order``, lower first (API 2.3).
    """

    name: str
    render: Callable[[Any], Any]
    side: str = "right"
    order: int = 0


KEY_ACTIONS = {"interrupt": "escape", "toggle_sidebar": "ctrl+b", "cycle_mode": "shift+tab"}
"""The terminal UI's own key actions and their default keys; ``ui.keys`` rebinds them (API 2.3)."""

RESERVED_KEYS = frozenset(
    {
        # the UI's own (KEY_ACTIONS, the command palette, quit) and focus movement
        "escape", "ctrl+c", "ctrl+p", "ctrl+q", "enter", "tab", "shift+tab", "ctrl+b",
        # the prompt: submit, newline, history and cursor movement, editing and clipboard
        "shift+enter", "alt+enter", "ctrl+j", "ctrl+m", "ctrl+i", "ctrl+h", "up", "down", "left", "right", "home",
        "end", "pageup", "pagedown", "backspace", "delete", "alt+delete", "alt+backspace", "ctrl+backspace",
        "ctrl+a", "ctrl+d", "ctrl+e", "ctrl+k", "ctrl+u", "ctrl+w", "ctrl+x", "ctrl+v", "ctrl+y", "ctrl+z",
        "ctrl+left", "ctrl+right", "ctrl+shift+a", "ctrl+shift+k", "ctrl+shift+left", "ctrl+shift+right",
        "shift+up", "shift+down", "shift+left", "shift+right", "shift+home", "shift+end",
        "super+c", "super+x", "super+y", "super+z", "super+backspace",
    }
)  # fmt: skip
"""Keys the terminal UI needs itself: no extension keybinding and no ``ui.keys`` entry may take them (API 2.3).

A built-in action may keep its own default (``cycle_mode`` stays on ``shift+tab``)."""

_FUNCTION_KEY = r"f(?:[1-9]|1[0-9]|2[0-4])"
_KEY = re.compile(
    rf"(?P<mods>(?:(?:ctrl|alt|shift|meta|super)\+)*)"
    rf"(?P<name>[a-z0-9]|{_FUNCTION_KEY}|escape|enter|tab|space|backspace|delete|insert|home|end|pageup|pagedown|up|down|left|right)"
)


def normalize_key(key: Any, what: str = "key") -> str:
    """``key`` stripped and lowercased, if it is a key a binding can take: modifiers (``ctrl``, ``alt``, ``shift``,
    ``meta``, ``super``) joined with ``+`` to a letter, a digit, ``f1``-``f24`` or a named key (``enter``,
    ``space``, ``up``, ``pageup``, …), spelled as Textual does.

    Without ``ctrl``, ``alt``, ``meta`` or ``super`` only a function key or ``insert`` is accepted: any other
    key, as a global one, would steal typing or editing.

    Raises:
        ValueError: starting with ``what``, if ``key`` is not such a key.
    """
    text = key.strip().lower() if isinstance(key, str) else ""
    found = _KEY.fullmatch(text)
    if found is None:
        raise ValueError(
            f"{what}: {key!r} is not a key name; use modifiers and a key joined with '+', "
            "such as ctrl+o, alt+x, f5 or ctrl+shift+left"
        )
    if text in RESERVED_KEYS:  # a key worth refusing by name, not for stealing typing
        return text
    mods = set(found["mods"].split("+")) - {""}
    if not mods - {"shift"} and not re.fullmatch(_FUNCTION_KEY, found["name"]) and found["name"] != "insert":
        raise ValueError(f"{what}: {key!r} would steal typing; add ctrl+ or alt+, or use a function key")
    return text


@dataclass
class KeybindingSpec:
    """A global key an extension binds to a function (see :meth:`Registry.register_keybinding`). API 2.3.

    Attributes:
        key: The key, in Textual's spelling (``ctrl+o``).
        run: Called as ``run(ctx)`` on a worker thread, like a slash command.
        description: What it does, one line; shown by ``/ui``.
        show: List the key in Textual's ``Footer`` widget (an extension widget may use one).
        name: What ``ui.keys`` calls it (default: the description).
        ext: The id of the extension that registered it.
        terminal: Needs the real terminal: the terminal UI suspends itself and runs ``run`` on its own thread, as for
            a ``terminal`` command, instead of on a worker thread. API 2.4.
    """

    key: str
    run: Callable[[Any], Any]
    description: str = ""
    show: bool = False
    name: str = ""
    ext: str = ""
    terminal: bool = False

    @property
    def label(self) -> str:
        """``name``, else ``description``, else ``key``."""
        return self.name or self.description or self.key

    @property
    def id(self) -> str:
        """What ``ui.keys`` calls it: ``<extension id>:<label>`` (just the label without an extension)."""
        return f"{self.ext}:{self.label}" if self.ext else self.label


@dataclass(frozen=True)
class KeyInfo:
    """One key of the terminal UI, as ``ctx.keybindings()`` lists it. API 2.3.

    Attributes:
        key: The key in Textual's spelling (``ctrl+o``), as the user's ``ui.keys`` left it.
        action: What it runs: a built-in action (``interrupt``, ``toggle_sidebar``, ``cycle_mode``) or an extension's
            ``<extension id>:<name>``, which is also what ``ui.keys`` calls it.
        description: One line saying what it does.
        source: ``"built-in"`` for minimal's own actions, else the id of the extension that bound it.
    """

    key: str
    action: str
    description: str
    source: str


@dataclass(frozen=True)
class CssSpec:
    """A Textual stylesheet an extension adds (see :meth:`Registry.register_css`). API 2.3.

    Attributes:
        name: What replaces it: registering the same ``name`` of the same extension again replaces it.
        css: The stylesheet text.
        ext: The id of the extension that registered it.
    """

    name: str
    css: str
    ext: str = ""

    @property
    def id(self) -> str:
        """``<extension id>:<name>``: how errors name it."""
        return f"{self.ext}:{self.name}" if self.ext else self.name


SETTING_SCHEMA_KEYS = ("description", "enum", "min", "max", "merge")
"""The keys of one entry of ``declare_settings``'s ``schema`` (API 2.3; ``merge`` API 2.4)."""

SETTING_MERGES = ("replace", "deep")
"""Values of a schema entry's ``merge``: ``replace`` (the default) lets the highest settings layer's value win; ``deep``
merges object values of every layer key by key (API 2.4)."""


def setting_matches(default: object, value: object) -> bool:
    """Whether a user ``value`` has the type of ``default``: ``bool`` is strict, a ``float`` default takes an ``int``."""
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(default, bool) and isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, (int, float))
    return isinstance(value, type(default))


def check_setting(default: object, value: object, schema: Mapping[str, Any] | None = None) -> str | None:
    """Why ``value`` is not a valid value of a setting whose default is ``default`` and whose schema entry is ``schema``;
    ``None`` if it is valid. The reason is a phrase such as ``must be int`` or ``must be one of 'a', 'b'``. API 2.3."""
    if not setting_matches(default, value):
        return f"must be {type(default).__name__}"
    schema = schema or {}
    if "enum" in schema and value not in schema["enum"]:
        return "must be one of " + ", ".join(repr(v) if isinstance(v, str) else str(v) for v in schema["enum"])
    if "min" in schema and value < schema["min"]:  # type: ignore[operator]
        return f"must be at least {schema['min']}"
    if "max" in schema and value > schema["max"]:  # type: ignore[operator]
        return f"must be at most {schema['max']}"
    return None


def check_schema(defaults: Mapping[str, Any], schema: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` if ``schema`` (``declare_settings``'s second argument) is malformed for ``defaults``: a key
    that is not a default, an entry that is not an object of :data:`SETTING_SCHEMA_KEYS`, a ``description`` that is not a
    string, an ``enum`` that is not a non-empty list of values of the default's type, ``min``/``max`` on a setting that
    is not a number, or a default that its own schema rejects. API 2.3."""
    for key, entry in schema.items():
        what = f"schema['{key}']"
        if key not in defaults:
            raise ValueError(f"schema names '{key}', which is not a declared setting (declared: {', '.join(defaults)})")
        if not isinstance(entry, Mapping):
            raise ValueError(f"{what} must be an object with {', '.join(SETTING_SCHEMA_KEYS)}")
        unknown = sorted(set(entry) - set(SETTING_SCHEMA_KEYS))
        if unknown:
            raise ValueError(f"{what}: unknown key(s) {', '.join(unknown)}; use {', '.join(SETTING_SCHEMA_KEYS)}")
        default = defaults[key]
        if "description" in entry and not isinstance(entry["description"], str):
            raise ValueError(f"{what}: description must be a string")
        if "enum" in entry:
            options = entry["enum"]
            if not isinstance(options, (list, tuple)) or not options:
                raise ValueError(f"{what}: enum must be a non-empty list")
            if not all(setting_matches(default, option) for option in options):
                raise ValueError(f"{what}: every enum value must be {type(default).__name__}, like the default")
        if "merge" in entry:
            if entry["merge"] not in SETTING_MERGES:
                raise ValueError(f"{what}: merge must be one of {', '.join(SETTING_MERGES)}")
            if entry["merge"] == "deep" and not isinstance(default, dict):
                raise ValueError(f"{what}: merge 'deep' needs an object setting; '{key}' is {type(default).__name__}")
        numeric = isinstance(default, (int, float)) and not isinstance(default, bool)
        for bound in ("min", "max"):
            if bound in entry:
                if not numeric:
                    raise ValueError(f"{what}: {bound} needs a number setting; '{key}' is {type(default).__name__}")
                if isinstance(entry[bound], bool) or not isinstance(entry[bound], (int, float)):
                    raise ValueError(f"{what}: {bound} must be a number")
        if "min" in entry and "max" in entry and entry["min"] > entry["max"]:
            raise ValueError(f"{what}: min is greater than max")
        problem = check_setting(default, default, entry)
        if problem:
            raise ValueError(f"{what}: the default {default!r} {problem}")


@dataclass(frozen=True)
class SettingsSpec:
    """The settings an extension declared with ``declare_settings`` and what they are now (see ``/ext settings``). API 2.3.

    Attributes:
        ext: The extension's id.
        defaults: Every setting and its default.
        schema: Each documented setting's ``description``, ``enum``, ``min``, ``max`` and ``merge`` (only the keys it gave).
        values: The effective values: the defaults with the user's valid values over them.
    """

    ext: str
    defaults: Mapping[str, Any]
    schema: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    values: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class ThemeSpec:
    """A colour theme an extension adds to the terminal UI (see :meth:`Registry.register_theme`).

    Attributes:
        name: Unique name; registering the same name again replaces it.
        dark: Whether it is a dark theme.
        colors: ``#rrggbb`` colours by name: ``background``, ``foreground``,
            ``accent`` and any of :data:`THEME_COLORS`.
    """

    name: str
    dark: bool
    colors: dict[str, str]


@dataclass(frozen=True)
class ThemeInfo:
    """The terminal UI's current colour theme, with every colour resolved (``ctx.theme``). API 2.3.

    Attributes:
        name: The theme's name.
        dark: Whether it is a dark theme.
        colors: ``#rrggbb`` by name (read-only): ``background``, ``foreground``, ``accent`` and every one of
            :data:`THEME_COLORS`, those a theme leaves out derived.
    """

    name: str
    dark: bool
    colors: Mapping[str, str] = field(hash=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "colors", types.MappingProxyType(dict(self.colors)))


@dataclass
class LogoSpec:
    """Pixel art shown in the terminal UI's welcome header instead of the built-in wordmark (see :meth:`Registry.register_logo`).

    Attributes:
        art: Pixel rows of equal length, one character per pixel: a key of ``colors``,
            or ``" "``/``"."`` for a transparent pixel.
        colors: Colour of each pixel character: ``#rrggbb`` or a theme variable such as ``$accent``.
        align: Where the header is aligned: ``"left"``, ``"center"`` or ``"right"``.
    """

    art: list[str]
    colors: dict[str, str]
    align: str = "center"


MODE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
"""The form of a mode name (it is typed as ``/mode <name>``); always ``fullmatch``."""

MODE_OFF = "off"
"""What ``/mode`` accepts to leave the current mode; no mode can be called that."""


@dataclass(frozen=True)
class ModeSpec:
    """A mode: a restriction on the tools the model may use, with an optional note for the system prompt (see :meth:`Registry.register_mode`).

    Attributes:
        name: Unique name; registering the same name again replaces it (keeping its place in the cycle).
        description: One line shown by ``/mode``.
        tools: Allow-list of tool names; ``None`` allows every tool that no other rule blocks.
        exclude_tools: Tool names the mode blocks.
        system_note: Appended to the system prompt while the mode is current.
        read_only: Also block every tool registered with ``confirm=True`` (it always asks: ``write``, ``edit``, ``bash``), unless ``tools`` lists it. A
            ``confirm(input, ctx)`` function does not count: ``read``, ``grep`` and ``glob`` use one to ask only outside the workspace.
    """

    name: str
    description: str
    tools: tuple[str, ...] | None = None
    exclude_tools: tuple[str, ...] = ()
    system_note: str = ""
    read_only: bool = False

    def block_reason(self, name: str, tool: Tool | None) -> str | None:
        """Why this mode stops the model from using tool ``name``; ``None`` if it may (``tool`` is its registration, ``None`` if it has none)."""
        listed = self.tools is not None and name in self.tools
        if self.tools is not None and not listed:
            return f"the {self.name} mode only allows {', '.join(self.tools) or 'no tools'}"
        if name in self.exclude_tools:
            return f"the {self.name} mode excludes it"
        if self.read_only and not listed and tool is not None and tool.confirm is True:
            return f"the {self.name} mode is read-only and {name} can change things"
        return None


PROMPT_SECTIONS = ("base", "environment", "extending", "instructions", "append")
"""The sections of the built-in system prompt, in order (see :func:`~minimal.core.app.build_system_prompt`).

``base``: the base prompt (``prompt.md``, or the ``prompt.base`` file); ``environment``: the working directory and
the date; ``extending``: how to extend minimal; ``instructions``: each ``prompt.files`` file (``AGENTS.md``);
``append``: the ``prompt.append`` settings. Sections extensions add follow them."""

PromptText = str | Callable[[Any], "str | None"]
"""The text of a prompt section: a string, or ``text(ctx)`` returning one (``None`` or ``""`` leaves the section out)."""


@dataclass(frozen=True)
class PromptEdit:
    """One change an extension made to the system prompt's sections (see :meth:`Registry.register_prompt_section`).

    Attributes:
        op: ``"add"`` (a section after the others), ``"replace"`` (``name`` takes the place of ``target``) or
            ``"remove"`` (``target`` goes).
        name: The section the edit creates; ``""`` for ``remove``.
        text: Its text; ``None`` for ``remove``.
        target: The section replaced or removed; ``""`` for ``add``.
    """

    op: str
    name: str = ""
    text: PromptText | None = None
    target: str = ""


def apply_prompt_edits(sections: list[tuple[str, Any]], edits: Iterable[PromptEdit]) -> list[tuple[str, Any]]:
    """``sections`` (``(name, text)`` pairs, in order) after ``edits``: added at the end, replaced in place, removed."""
    out = list(sections)
    for edit in edits:
        names = [name for name, _ in out]
        if edit.op == "add":
            if edit.name not in names:
                out.append((edit.name, edit.text))
        elif edit.op == "replace":
            out[names.index(edit.target)] = (edit.name, edit.text)
        else:
            del out[names.index(edit.target)]
    return out


def _names(what: str, values: Iterable[str]) -> tuple[str, ...]:
    """``values`` as a tuple of tool names; ``ValueError`` if it is a bare string or holds anything but strings."""
    problem = ValueError(f"register_mode: {what} must be a collection of tool names")
    if isinstance(values, str):
        raise problem
    try:
        names = tuple(values)
    except TypeError:
        raise problem from None
    if not all(isinstance(n, str) for n in names):
        raise problem
    return names


class Registry:
    """Collects tools, commands, providers, prompt additions, event handlers, widgets, status segments, themes, the logo, panels and renderers.

    Attributes:
        tools: Tools offered to the model, by name, in registration order.
        commands: Slash commands added by extensions, by name.
        builtin_commands: minimal's own slash commands, by name; an extension command of the
            same name replaces one.
        providers: Model integrations, by name (see :mod:`minimal.providers`).
        prompt_edits: What extensions did to the system prompt's sections, in order (see :meth:`prompt_section_names`).
        modes: Modes by name, in registration order (the order ``cycle_mode`` goes through).
        widgets: Visual components for the terminal UI, by name.
        status: Status-line segments for the terminal UI, by name.
        themes: Colour themes for the terminal UI, by name.
        logo: Pixel art for the welcome header, or ``None`` for the built-in wordmark.
        panels: Styled-text panels for the terminal UI, by name.
        renderers: Transcript block renderers, by kind (``fence:<language>``, ``blockquote:alert``, ``tool:<name>``).
        keybindings: Global keys extensions bound, by key (API 2.3).
        css: Stylesheets extensions added for the terminal UI, by ``<extension id>:<name>`` (API 2.3).
        declared_settings: What each extension declared with ``declare_settings``, by extension id (API 2.3).
        problems: Non-fatal problems extensions reported with ``Extension.report_problem`` during the last load, as
            ``"<extension id>: <text>"`` (API 2.4).
        context: The app's ``ctx`` that ``Extension.ctx`` hands out once ``register`` has returned; ``None`` when no app
            owns the registry (``minimal ext check``), and kept across :meth:`reset` (API 2.4).
        command_wrapper: ``fn(argv, ctx) -> argv`` that rewrites the argv of every ``bash`` call, or ``None`` (API 2.5).
    """

    def __init__(self) -> None:
        self.tools: dict[str, Tool] = {}
        self.commands: dict[str, Command] = {}
        self.builtin_commands: dict[str, Command] = {}
        self.providers: dict[str, ProviderSpec] = {}
        self.prompt_edits: list[PromptEdit] = []
        self.modes: dict[str, ModeSpec] = {}
        self.widgets: dict[str, WidgetSpec] = {}
        self.status: dict[str, StatusSpec] = {}
        self.themes: dict[str, ThemeSpec] = {}
        self.logo: LogoSpec | None = None
        self.panels: dict[str, PanelSpec] = {}
        self.renderers: dict[str, RendererSpec] = {}
        self._handlers: dict[str, list[EventHandler]] = {}
        self.keybindings: dict[str, KeybindingSpec] = {}
        self.css: dict[str, CssSpec] = {}
        self.declared_settings: dict[str, SettingsSpec] = {}
        self.problems: list[str] = []
        self.context: Context | None = None
        self.command_wrapper: Callable[[list[str], Any], list[str]] | None = None
        self._placed: dict[tuple[str, str], int] = {}
        self._disposers: list[Callable[[], Any]] = []

    def reset(self) -> None:
        """Forget everything registered, keeping the same container objects.

        The containers are cleared in place because the agent loop holds this
        registry and re-reads ``tools`` on every model request: a reload during
        a turn offers the new tools on the next request.
        """
        self.tools.clear()
        self.command_wrapper = None
        self.commands.clear()
        self.builtin_commands.clear()
        self.providers.clear()
        self.prompt_edits.clear()
        self.modes.clear()
        self.widgets.clear()
        self.status.clear()
        self.themes.clear()
        self.logo = None
        self.panels.clear()
        self.renderers.clear()
        self.keybindings.clear()
        self.css.clear()
        self.declared_settings.clear()
        self.problems.clear()
        self._placed.clear()
        self._handlers.clear()
        self._disposers.clear()

    def add_tool(self, tool: Tool) -> None:
        """Register a ready-made ``Tool``, replacing any tool with the same name."""
        self.tools[tool.name] = tool

    def register_tool(
        self,
        name: str,
        run: ToolRun,
        description: str = "",
        input_schema: dict | None = None,
        confirm: bool | Callable[[dict, Any], bool] = False,
        subject_key: str | None = None,
        read_only: bool | Callable[[dict, Any], bool] = False,
    ) -> None:
        """Build and register a tool. ``input_schema`` defaults to an empty object.

        Raises:
            ValueError: if ``name`` is empty or ``run`` is not callable, or ``read_only`` is neither a bool nor a callable.
        """
        if not name or not callable(run):
            raise ValueError("register_tool: name and run are required")
        if not isinstance(read_only, bool) and not callable(read_only):
            raise ValueError("register_tool: read_only must be a bool or a callable (input, ctx) -> bool")
        schema = input_schema or {"type": "object", "properties": {}}
        self.add_tool(Tool(name, description, schema, run, confirm, subject_key, read_only))

    def register_command(
        self,
        name: str,
        run: CommandRun,
        description: str = "",
        terminal: bool = False,
        complete: CommandComplete | None = None,
    ) -> None:
        """Register a slash command, available as ``/name``.

        Set ``terminal`` when the command needs the real terminal (prompts,
        menus, a browser login): the TUI suspends itself while it runs.
        ``complete(args, ctx)`` returns the completions of the argument text typed after ``/name `` (API 2.3); each
        one replaces the whole argument text, and the terminal UI offers them as the user types.

        Raises:
            ValueError: if ``run`` is not callable, or ``complete`` is neither ``None`` nor callable.
        """
        if not callable(run):
            raise ValueError("register_command: run is required")
        if complete is not None and not callable(complete):
            raise ValueError("register_command: complete must be callable")
        self.commands[name] = Command(run, description, terminal, complete=complete)

    def register_builtin_command(
        self,
        name: str,
        run: CommandRun,
        description: str = "",
        terminal: bool = False,
        complete: CommandComplete | None = None,
    ) -> None:
        """Register one of minimal's own slash commands (see :meth:`register_command`).

        Raises:
            ValueError: if ``run`` is not callable.
        """
        if not callable(run):
            raise ValueError("register_builtin_command: run is required")
        self.builtin_commands[name] = Command(run, description, terminal, builtin=True, complete=complete)

    def register_widget(
        self,
        name: str,
        create: Callable[[Any], Any],
        area: str = "sidebar",
        *,
        order: int = 0,
        title: str | None = None,
        collapsible: bool = False,
    ) -> None:
        """Add a visual component to the terminal UI, replacing any widget with the same name.

        ``create(ctx)`` receives the :class:`~minimal.core.context.Context` and returns a
        ``textual.widget.Widget``, placed in ``area`` (:data:`WIDGET_AREAS`: ``"top"``, ``"bottom"``,
        ``"sidebar"``, ``"left"`` (a sidebar on the left) or ``"footer"`` (below the status line)).
        Widgets and panels of one area are stacked by ``order`` (lower first), then in registration order;
        the user may move, reorder or hide any of them (``ui.widgets`` in the settings, ``/ui``). Style it
        with its own ``DEFAULT_CSS``. The ``top``, ``bottom`` and ``footer`` areas size to their content, so
        give the widget a height and do not ``dock`` it (a docked widget leaves the area zero rows tall). If
        the widget has a method ``refresh_state(ctx)``, the TUI calls it after
        mount, after every turn, after every slash command and after every reload.
        If it has a method ``refresh_live(ctx, event)``, the TUI calls it on the UI
        thread when a turn or command starts (``{"kind": "start", "turn": bool}``),
        after each tool call is shown (``{"kind": "tool_call", "call": dict}``) and
        after each tool result is shown (``{"kind": "tool_result", "call": dict,
        "result": dict}``, where ``result`` is the ``tool_result`` block).

        The widget is a Textual widget; a :meth:`register_panel` needs no Textual code.

        ``title`` (API 2.3) draws a heading line above the widget (muted and bold; ``ui.widgets.<name>.title`` overrides
        it, an empty one hides it); with ``collapsible`` a click or Enter on the heading collapses the widget to it
        (``ui.widgets.<name>.collapsed`` does too, and ``/ui collapse|expand``). The widget is wrapped in a container
        then, so ``ctx.widget(name)`` still returns the widget itself.

        Raises:
            ValueError: if ``name`` is empty, ``create`` is not callable, ``area`` is unknown, ``order``
                is not an integer, ``title`` is neither a string nor ``None`` or ``collapsible`` is not a bool.
        """
        if not name or not callable(create):
            raise ValueError("register_widget: name and create are required")
        if area not in WIDGET_AREAS:
            raise ValueError(f"register_widget: area must be one of {', '.join(WIDGET_AREAS)}")
        self._check_order("register_widget", order)
        self._check_heading("register_widget", title, collapsible)
        self.widgets[name] = WidgetSpec(name, create, area, order, title, collapsible)
        self._placed.setdefault(("widget", name), len(self._placed))

    @staticmethod
    def _check_heading(what: str, title: Any, collapsible: Any) -> None:
        if title is not None and not isinstance(title, str):
            raise ValueError(f"{what}: title must be a string or None")
        if not isinstance(collapsible, bool):
            raise ValueError(f"{what}: collapsible must be a bool")

    @staticmethod
    def _check_order(what: str, order: Any) -> None:
        if isinstance(order, bool) or not isinstance(order, int):
            raise ValueError(f"{what}: order must be an integer")

    def placement_index(self, kind: str, name: str) -> int:
        """Where the ``"widget"``, ``"panel"`` or ``"status"`` called ``name`` was first registered (it breaks ties of ``order``)."""
        return self._placed.get((kind, name), len(self._placed))

    def register_status(
        self, name: str, render: Callable[[Any], Any], side: str = "right", *, order: int = 0
    ) -> None:
        """Add a segment to the terminal UI's status line, replacing any segment with the same name.

        ``render(ctx)`` receives the :class:`~minimal.core.context.Context` and returns ``None`` to
        show nothing this time, a ``str``, a ``(text, style)`` tuple or a list of ``str`` and
        ``(text, style)`` pieces; ``style`` is space-separated names from :data:`STYLES`
        (``"bold muted"``). The terminal UI also accepts a ``textual.content.Content``. It is
        called whenever the status line is redrawn, so keep it cheap. ``side`` is
        ``"left"`` (after the git branch) or ``"right"`` (before the model). Segments of a side go by
        ``order`` (lower first; minimal's own segments are at -40 to 0 on the left and 100 to 110 on the right),
        then in registration order; the user may move, reorder or hide any of them (``ui.status``, ``/ui``).

        Raises:
            ValueError: if ``name`` is empty, ``render`` is not callable, ``side`` is unknown or ``order``
                is not an integer.
        """
        if not name or not callable(render):
            raise ValueError("register_status: name and render are required")
        if side not in STATUS_SIDES:
            raise ValueError("register_status: side must be left or right")
        self._check_order("register_status", order)
        self.status[name] = StatusSpec(name, render, side, order)
        self._placed.setdefault(("status", name), len(self._placed))

    def register_panel(
        self,
        name: str,
        render: Callable[[Any], Any],
        area: str = "sidebar",
        live: Callable[[Any, dict], Any] | None = None,
        interval: float = 0.0,
        *,
        order: int = 0,
        title: str | None = None,
        collapsible: bool = False,
    ) -> None:
        """Add a panel of styled text lines that any frontend can draw, replacing any panel with the same name.

        ``render(ctx)`` receives the :class:`~minimal.core.context.Context` and returns ``None`` to hide
        the panel, a ``str`` (one line per ``"\\n"``) or a list of lines; each line is a ``str``, a
        ``(text, style)`` tuple or a list of those pieces. ``style`` is space-separated names from
        :data:`STYLES` (``"bold muted"``); ``""`` is the default style. It is called after mount, after
        every turn, slash command and reload, after each ``live`` event and every ``interval`` seconds,
        on the UI thread: keep it cheap and never block.

        ``live(ctx, event)`` is called on the UI thread with ``{"kind": "start", "turn": bool}`` when a
        turn or command starts, ``{"kind": "tool_call", "call": dict}`` after a tool call is shown,
        ``{"kind": "tool_result", "call": dict, "result": dict}`` after its result is shown and
        ``{"kind": "end"}`` after every turn or command and after every (re)mount; the panel is redrawn after each.
        ``interval`` > 0 also redraws it every ``interval`` seconds. A panel that raises is
        hidden and reported once.

        ``area`` is one of :data:`WIDGET_AREAS`; ``order`` stacks the panels and widgets of an area (see
        :meth:`register_widget`).

        ``title`` (API 2.3) draws a heading line above the panel's lines, muted and bold, in every theme;
        ``ui.widgets.<name>.title`` overrides it and an empty one hides it. With ``collapsible``, a click or Enter on the
        heading collapses the panel to it, and ``ui.widgets.<name>.collapsed`` (``/ui collapse|expand``) does too.
        A panel that renders nothing hides its heading as well.

        Raises:
            ValueError: if ``name`` is empty, ``render`` is not callable, ``area`` is unknown,
                ``live`` is not callable, ``interval`` is not a number >= 0, ``order`` is not an integer, ``title`` is
                neither a string nor ``None`` or ``collapsible`` is not a bool.
        """
        if not name or not callable(render):
            raise ValueError("register_panel: name and render are required")
        if area not in WIDGET_AREAS:
            raise ValueError(f"register_panel: area must be one of {', '.join(WIDGET_AREAS)}")
        if live is not None and not callable(live):
            raise ValueError("register_panel: live must be callable")
        if isinstance(interval, bool) or not isinstance(interval, (int, float)) or interval < 0:
            raise ValueError("register_panel: interval must be a number of seconds >= 0")
        self._check_order("register_panel", order)
        self._check_heading("register_panel", title, collapsible)
        self.panels[name] = PanelSpec(name, render, area, live, float(interval), order, title, collapsible)
        self._placed.setdefault(("panel", name), len(self._placed))

    def register_css(self, name: str, css: str, ext: str = "") -> None:
        """Add a Textual stylesheet to the terminal UI, replacing the one of the same ``name`` (and ``ext``). API 2.3.

        It is applied after the UI's own styles and before the user's ``ui.css``, on every load and reload, and is gone
        once the extension is no longer loaded. A stylesheet that does not parse is reported once as a UI error and
        ignored. The selectors the UI keeps stable are listed in ``docs/extensions.md`` (*Styling the terminal UI*).

        Raises:
            ValueError: if ``name`` is empty or ``css`` is not a string.
        """
        if not isinstance(name, str) or not name:
            raise ValueError("register_css: name is required")
        if not isinstance(css, str):
            raise ValueError("register_css: css must be a string")
        spec = CssSpec(name, css, ext)
        self.css[spec.id] = spec

    def register_keybinding(
        self,
        key: str,
        run: Callable[[Any], Any],
        description: str = "",
        *,
        show: bool = False,
        name: str = "",
        ext: str = "",
        terminal: bool = False,
    ) -> KeybindingSpec | None:
        """Bind the global key ``key`` to ``run(ctx)``, replacing (and returning) any binding of that key.

        ``key`` is spelled as Textual does (:func:`normalize_key`): ``ctrl+o``, ``alt+x``, ``f5``,
        ``ctrl+shift+left``. Keys the terminal UI needs itself are refused (:data:`RESERVED_KEYS`), and so
        is a bare letter, which would steal typing: use ``ctrl+``, ``alt+`` or a function key. ``name`` (else
        ``description``) is what ``ui.keys`` calls the binding to give it another key. ``ext`` is the id of the
        registering extension (the facade sets it). With ``terminal`` the terminal UI suspends itself and runs ``run``
        on the UI thread, in the real terminal, like a ``terminal`` command (API 2.4).

        Returns:
            The binding that ``key`` replaced, if any.

        Raises:
            ValueError: if ``key`` is not a valid, unreserved key, ``run`` is not callable, ``description`` or
                ``name`` is not a string, or another key of the same extension already has that name.
        """
        if not callable(run):
            raise ValueError("register_keybinding: run is required")
        if not isinstance(description, str) or not isinstance(name, str):
            raise ValueError("register_keybinding: description and name must be strings")
        key = normalize_key(key, "register_keybinding")
        if key in RESERVED_KEYS:
            raise ValueError(f"register_keybinding: {key} is reserved for minimal; choose another key")
        spec = KeybindingSpec(key, run, description, bool(show), name, ext, bool(terminal))
        clash = next((s for k, s in self.keybindings.items() if k != key and s.id == spec.id), None)
        if clash is not None:
            raise ValueError(
                f"register_keybinding: {spec.id!r} already names {clash.key}; give this binding another name="
            )
        replaced = self.keybindings.get(key)
        self.keybindings[key] = spec
        return replaced

    def register_renderer(self, kind: str, render: Callable[[Any, dict], Any]) -> None:
        """Draw a kind of transcript block yourself, replacing any renderer of the same kind.

        ``kind`` is ``"fence:<language>"`` (a Markdown code fence, such as ``fence:mermaid``),
        ``"blockquote:alert"`` (a GitHub alert such as ``> [!NOTE]``) or ``"tool:<name>"`` (the body of a
        call to that tool). ``render(ctx, block)`` returns ``None`` to keep the default drawing, a
        ``str`` or a list of lines (as for :meth:`register_panel`). ``block`` is:

        - ``fence:<language>``: ``{"kind", "language", "source", "closed", "width"}``; while the
          fence still streams, ``source`` holds only its complete lines.
        - ``blockquote:alert``: ``{"kind", "alert", "text", "width"}`` with ``alert`` one of ``note``,
          ``tip``, ``important``, ``warning``, ``caution`` and ``text`` the first paragraph after the marker.
        - ``tool:<name>``: ``{"kind", "call", "result"}``; ``result`` is ``None`` when the call is shown
          and the ``tool_result`` block when it finishes (called again).

        A renderer that raises is reported once and the default drawing is used.

        Raises:
            ValueError: if ``kind`` is not one of those forms or ``render`` is not callable.
        """
        if not isinstance(kind, str) or not RENDERER_KIND.fullmatch(kind):
            raise ValueError(
                f"register_renderer: unknown kind {kind!r}; use 'fence:<language>', 'blockquote:alert' or 'tool:<name>'"
            )
        if not callable(render):
            raise ValueError("register_renderer: render is required")
        self.renderers[kind] = RendererSpec(kind, render)

    def register_theme(
        self, name: str, *, dark: bool, background: str, foreground: str, accent: str, **colors: str
    ) -> None:
        """Add a colour theme to the terminal UI (pick it with ``/theme``), replacing any with the same name.

        Colours are ``#rrggbb`` strings. ``background``, ``foreground`` and
        ``accent`` are required; the optional ones (:data:`THEME_COLORS`) are
        derived from those when left out:

        - ``surface``, ``panel``: raised backgrounds (code blocks, dialogs; highlighted rows)
        - ``secondary``: file paths in tool calls
        - ``success``, ``warning``, ``error``: states, icons and the permission dialog
        - ``muted``, ``dim``: secondary and faint text
        - ``border``, ``focus``: separators, and the prompt's lines while it has focus
        - ``user_bg``, ``pending_bg``, ``success_bg``, ``error_bg``: user messages and tool calls by state
        - ``code``: inline code in replies
        - ``model``, ``path``, ``status_bg``, ``git_clean``, ``git_dirty``: the status line
        - ``selection``: selected text in inputs
        - ``diff_added``, ``diff_removed``: lines of an edit's diff

        The built-in ``minimal`` theme cannot be replaced.

        Raises:
            ValueError: if ``name`` is empty, a colour name is unknown or a value is not ``#rrggbb``.
        """
        if not name:
            raise ValueError("register_theme: name is required")
        unknown = sorted(set(colors) - set(THEME_COLORS))
        if unknown:
            raise ValueError(f"register_theme: unknown colour(s) {', '.join(unknown)}; use {', '.join(THEME_COLORS)}")
        palette = {"background": background, "foreground": foreground, "accent": accent, **colors}
        bad = [key for key, value in palette.items() if not (isinstance(value, str) and _HEX_COLOR.fullmatch(value))]
        if bad:
            raise ValueError(f"register_theme: not a #rrggbb colour: {', '.join(bad)}")
        self.themes[name] = ThemeSpec(name, bool(dark), palette)

    def register_logo(self, art: list[str], colors: dict[str, str], align: str = "center") -> None:
        """Replace the default wordmark in the terminal UI's welcome header with pixel art.

        ``art`` is a list of equal-length strings, one character per pixel;
        ``" "`` and ``"."`` are transparent. Two pixel rows make one terminal
        row (drawn with half blocks), so pixels are roughly square. ``colors``
        maps every other character to ``#rrggbb`` or a theme variable
        (``$accent``, ``$foreground``, ``$muted``, … see ``minimal.ui.tui.theme``),
        so the art can follow ``/theme``. Lines wider than the terminal are clipped.
        ``align`` places the logo and the header text under it: ``"left"``,
        ``"center"`` (default) or ``"right"``.

        A later call replaces an earlier one: with several logo extensions the
        last one loaded wins (the project folder after the global one,
        alphabetical within a folder). ``scripts/logo.py IMAGE`` in the repository turns an
        image into a logo extension.

        Raises:
            ValueError: if ``align`` is not ``"left"``, ``"center"`` or ``"right"``, the art
                is empty or ragged, a colour key is not a single drawable character, a colour
                is not ``#rrggbb`` or ``$variable``, or a pixel has no colour.
        """
        if align not in LOGO_ALIGN:
            raise ValueError(f"register_logo: align must be 'left', 'center' or 'right', not {align!r}")
        if not art or not all(isinstance(row, str) and row for row in art):
            raise ValueError("register_logo: art must be a non-empty list of non-empty strings")
        if len({len(row) for row in art}) != 1:
            raise ValueError("register_logo: art rows must all have the same length")
        bad = [key for key in colors if not (isinstance(key, str) and len(key) == 1) or key in LOGO_TRANSPARENT]
        if bad:
            raise ValueError(
                f"register_logo: colour keys must be single characters other than space and '.': {', '.join(map(repr, bad))}"
            )
        bad = [
            key
            for key, value in colors.items()
            if not (isinstance(value, str) and (_HEX_COLOR.fullmatch(value) or _THEME_VARIABLE.fullmatch(value)))
        ]
        if bad:
            raise ValueError(f"register_logo: not a #rrggbb colour or $variable: {', '.join(bad)}")
        missing = sorted(set("".join(art)) - set(colors) - set(LOGO_TRANSPARENT))
        if missing:
            raise ValueError(f"register_logo: no colour for pixel(s) {', '.join(map(repr, missing))}")
        self.logo = LogoSpec(list(art), dict(colors), align)

    def add_provider(self, spec: ProviderSpec) -> None:
        """Register a ready-made ``ProviderSpec``, replacing any with the same name.

        Raises:
            ValueError: if ``name`` or ``default_model`` is empty or ``create`` is not callable.
        """
        if not spec.name or not spec.default_model or not callable(spec.create):
            raise ValueError("add_provider: name, create and default_model are required")
        self.providers[spec.name] = spec

    def register_provider(
        self,
        name: str,
        create: Callable[[], Provider],
        default_model: str,
        env_keys: tuple[str, ...] = (),
        description: str = "",
    ) -> None:
        """Register a model integration, selectable with ``--provider name`` or ``/provider name``.

        ``create()`` must return an object implementing
        :class:`~minimal.providers.base.Provider`.

        Raises:
            ValueError: if ``name`` or ``default_model`` is empty or ``create`` is not callable.
        """
        if not name or not default_model or not callable(create):
            raise ValueError(
                "register_provider: name, create and default_model are required"
            )
        self.add_provider(
            ProviderSpec(name, create, default_model, tuple(env_keys), description)
        )

    def on(self, event: str, handler: EventHandler) -> None:
        """Subscribe ``handler`` to ``event`` (see the module docstring for events).

        Raises:
            ValueError: if ``event`` is not one of :data:`EVENTS`.
        """
        check_event(event)
        self._handlers.setdefault(event, []).append(handler)

    def append_system_prompt(self, text: str) -> None:
        """Add a paragraph to the end of the system prompt (a section of its own, named ``append:<n>``)."""
        names = self.prompt_section_names()
        n = len(self.prompt_edits) + 1
        while f"append:{n}" in names:
            n += 1
        self.prompt_edits.append(PromptEdit("add", f"append:{n}", text))

    def prompt_section_names(self) -> list[str]:
        """The names of the system prompt's sections in order: the built-in ones (:data:`PROMPT_SECTIONS`) with the extensions' edits applied."""
        return [name for name, _ in apply_prompt_edits([(name, None) for name in PROMPT_SECTIONS], self.prompt_edits)]

    def register_prompt_section(self, name: str, text: PromptText, *, replace: str | None = None) -> None:
        """Add a named section to the system prompt, or replace one.

        ``text`` is a string or ``text(ctx)`` returning one, called every time the prompt is built; a section whose
        text is empty (or ``None``) is left out. Without ``replace`` the section goes after the others; if ``name``
        already exists (``base``, one of an extension) its text is replaced in place. With ``replace="base"``
        ``name`` takes the place of that section, which must exist: a built-in one (:data:`PROMPT_SECTIONS`) or
        one registered earlier (extensions load in a fixed order, so register yours after the one it replaces).

        Raises:
            ValueError: if ``name`` is empty or ``text`` is neither a string nor callable, ``replace`` names no
                section, or ``name`` is already a different section than the one replaced.
        """
        if not isinstance(name, str) or not name:
            raise ValueError("register_prompt_section: name is required")
        if not isinstance(text, str) and not callable(text):
            raise ValueError("register_prompt_section: text must be a string or a function returning one")
        names = self.prompt_section_names()
        if replace is None or replace == name:
            if name in names:
                self.prompt_edits.append(PromptEdit("replace", name, text, name))
            else:
                self.prompt_edits.append(PromptEdit("add", name, text))
            return
        if replace not in names:
            raise ValueError(f"register_prompt_section: no section {replace!r} to replace (sections: {', '.join(names)})")
        if name in names:
            raise ValueError(f"register_prompt_section: {name!r} is already a section; remove it first or use a new name")
        self.prompt_edits.append(PromptEdit("replace", name, text, replace))

    def remove_prompt_section(self, name: str) -> None:
        """Take a section out of the system prompt: a built-in one (:data:`PROMPT_SECTIONS`) or one registered earlier.

        Raises:
            ValueError: if there is no such section.
        """
        names = self.prompt_section_names()
        if name not in names:
            raise ValueError(f"remove_prompt_section: no section {name!r} (sections: {', '.join(names)})")
        self.prompt_edits.append(PromptEdit("remove", target=name))

    def register_mode(
        self,
        name: str,
        *,
        description: str,
        tools: Iterable[str] | None = None,
        exclude_tools: Iterable[str] = (),
        system_note: str = "",
        read_only: bool = False,
    ) -> None:
        """Register a mode, replacing any mode of the same name (it keeps its place in the order).

        While it is the current mode (``ctx.set_mode``, ``/mode``) the model may use only the tools ``tools``
        lists (``None``: every tool), but those in ``exclude_tools``; with ``read_only``, tools registered with
        ``confirm=True`` (they always ask: the ones with side effects) are blocked too unless ``tools`` lists them. Blocked tools are
        not offered to the model and a call to one is answered with an error. ``system_note`` is appended to the
        system prompt. Names in ``tools`` and ``exclude_tools`` need not be registered tools.

        Raises:
            ValueError: if ``name`` is not lowercase letters, digits, ``_`` and ``-`` (starting with a letter or
                digit) or is ``"off"``, ``description`` or ``system_note`` is not a string, ``tools`` or
                ``exclude_tools`` is not a collection of names, or ``read_only`` is not a bool.
        """
        if not isinstance(name, str) or not MODE_NAME.fullmatch(name) or name == MODE_OFF:
            raise ValueError(
                f"register_mode: name {name!r} must be lowercase letters, digits, '_' or '-' and not {MODE_OFF!r}"
            )
        if not isinstance(description, str) or not isinstance(system_note, str):
            raise ValueError("register_mode: description and system_note must be strings")
        if not isinstance(read_only, bool):
            raise ValueError("register_mode: read_only must be a bool")
        allow = None if tools is None else _names("tools", tools)
        self.modes[name] = ModeSpec(name, description, allow, _names("exclude_tools", exclude_tools), system_note, read_only)

    def emit(self, event: str, payload: dict, *, strict: bool = False) -> list:
        """Call every handler of ``event`` in order and return their non-``None`` results.

        A failing handler is reported on stderr and skipped, so one broken
        extension cannot break the agent loop, except :class:`TurnInterrupted`,
        which propagates to the caller.

        With ``strict``, a failing handler's exception propagates instead. The
        agent loop uses it for ``tool_call``: a guard that crashed has not
        approved the call, so the call must not run.
        """
        results = []
        for handler in self._handlers.get(event, []):
            try:
                result = handler(payload)
            except TurnInterrupted:
                raise
            except Exception as e:
                if strict:
                    raise
                print(f'[extension] error in "{event}" handler: {e}', file=sys.stderr)
                continue
            if result is not None:
                results.append(result)
        return results

    def set_command_wrapper(self, fn: Callable[[list[str], Any], list[str]]) -> None:
        """Rewrite the argv of every ``bash`` call with ``fn(argv, ctx) -> argv`` (the seam a sandbox plugs into).

        Raises:
            ValueError: if ``fn`` is not callable or a wrapper is already registered.
        """
        if not callable(fn):
            raise ValueError("set_command_wrapper: fn must be callable")
        if self.command_wrapper is not None:
            raise ValueError("a command wrapper is already registered")
        self.command_wrapper = fn

    def on_dispose(self, fn: Callable[[], Any]) -> None:
        """Call ``fn()`` at the next :meth:`dispose`: before a reload and when minimal exits.

        Raises:
            ValueError: if ``fn`` is not callable.
        """
        if not callable(fn):
            raise ValueError("on_dispose: fn must be callable")
        self._disposers.append(fn)

    def dispose(self) -> None:
        """Call every :meth:`on_dispose` function, last registered first, then forget them.

        A failing one is reported on stderr and the rest still run.
        """
        disposers, self._disposers = self._disposers, []
        for fn in reversed(disposers):
            try:
                fn()
            except Exception as e:
                print(f"[extension] error in dispose: {e}", file=sys.stderr)
