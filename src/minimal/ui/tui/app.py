"""The interactive terminal UI, built with Textual.

Layout, top to bottom: the ``top`` extension area, the transcript (a welcome
header (the built-in wordmark or an extension's pixel-art logo), then user messages, assistant
replies, tool calls and command output), the ``bottom`` extension area, the
working indicator, the prompt, the status line (model, provider, directory,
git branch, and extension segments) and the ``footer`` area. The ``sidebar`` area is a column on the right (or the
left, or hidden: ``ui.sidebar``) and ``left`` another on the left; they hold extension widgets and panels (see
:meth:`~minimal.extensions.registry.Registry.register_widget` and ``register_panel``), stacked by their ``order``.
The ``ui.*`` settings and ``/ui`` move, reorder and hide widgets and status segments, set the density and the
prompt's glyph and placeholder, rebind keys and add a stylesheet (:meth:`MinimalTui.apply_ui`); a reload applies
them. Colours come from the
active theme's CSS variables and glyphs from :mod:`minimal.ui.tui.theme`.

Turns and slash commands run in a worker thread so the UI stays responsive;
:class:`~minimal.ui.tui.frontend.TuiFrontend` hands their output and confirmations back to the UI
thread. Esc interrupts the turn in progress; ``shift+tab`` cycles the mode (``ui.keys`` rebinds these and the
extensions' keybindings, :meth:`MinimalTui.apply_keys`). Anything printed (slash-command
output, extension messages) is shown in the transcript. Commands marked
``terminal`` run with the UI suspended. The prompt is :class:`~minimal.ui.tui.composer.Composer`: it stays usable during a
turn (a message is queued, a command refused), and it owns history, ``@file`` mentions and completions.
"""

from __future__ import annotations

import asyncio
import itertools
import sys
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from textual import events, work
from textual.app import App as TextualApp
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.css.stylesheet import Stylesheet, StylesheetParseError
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Markdown, Static

from minimal import config
from minimal.core.app import ExitRepl
from minimal.core.host import Host, HostStatus
from minimal.core.layout import Layout, Placed
from minimal.core.mentions import Expansion, split_attachments
from minimal.extensions.registry import KEY_ACTIONS, KeybindingSpec, StyledLine, ThemeInfo, styled_line, styled_lines
from minimal.providers.base import image_summary
from minimal.ui.tui import theme
from minimal.ui.tui.composer import Composer, ComposerPanel, QueuedView, ui_setting
from minimal.ui.tui.frontend import TuiFrontend, theme_command
from minimal.ui.tui.markdown import RenderedFence, TranscriptMarkdown
from minimal.ui.tui.notify import DEFAULT_AFTER, sequence, waiting_sequence
from minimal.ui.tui.palette import SlashCommands, needs_args
from minimal.ui.tui.widgets import PREVIEW_LINES, Header, PanelView, Section, ThinkingBlock, ToolBlock, ToolDraft, to_content

REPLAY_LIMIT = 200
"""Most messages of a resumed session drawn in the transcript."""

TEXT_INTERVAL = 0.05
"""Shortest time in seconds between two redraws of the reply being streamed."""

TEXT_MAX_INTERVAL = 1.0
"""Longest time in seconds between two redraws of the reply being streamed, however slow one is."""

TEXT_IDLE_RATIO = 4
"""Drawing a chunk costs time proportional to the Markdown block it extends (a code fence is highlighted again whole),
so the next redraw waits this many times what the last one took: streaming never takes over the UI thread."""

PLACEHOLDER = "Message, or / for commands"
"""The prompt's hint (``ui.placeholder`` replaces it)."""

PRIORITY_ACTIONS = frozenset({"cycle_mode"})
"""Key actions that fire even while the prompt has the focus. ``shift+tab`` moves the focus (the screen's own
binding) unless it is priority; ``cycle_mode`` still lets the key move the focus when it does not apply
(:meth:`MinimalTui.check_action`)."""

EXT_KEY_ID = "ext-key:"
"""Prefix of the ids of the Textual bindings that run extension keybindings (:meth:`MinimalTui.apply_keys`)."""

INVALIDATE_DELAY = 0.03
"""Seconds a redraw asked for with ``ctx.invalidate()`` waits, so that a burst of calls from threads costs one redraw."""


def _css_problem(error: Exception) -> str:
    """A one-line reason a stylesheet did not parse: the first error's line and message."""
    if isinstance(error, StylesheetParseError):
        for rule in error.errors.rules:
            for token, message in rule.errors:
                line = (token.referenced_by or token).location[0] + 1
                return f"line {line}: {getattr(message, 'summary', message)}"
    return str(error) or type(error).__name__


@contextmanager
def _outside_event_loop() -> Iterator[None]:
    """Hide Textual's running loop from synchronous code run on the UI thread.

    A terminal command (``terminal=True``, such as ``/setup``) may use a prompt toolkit that calls ``asyncio.run``,
    which refuses to start while a loop is running in the thread. The UI loop
    is blocked for the whole command anyway, so a nested loop is safe; running
    the command on the UI thread also keeps Ctrl-C working for it.
    """
    loop = asyncio.get_running_loop()
    asyncio.events._set_running_loop(None)
    try:
        yield
    finally:
        asyncio.events._set_running_loop(loop)


def _short_path(path: str) -> str:
    """``path`` with the home directory written as ``~``."""
    home = str(Path.home())
    return (
        "~" + path[len(home) :] if path == home or path.startswith(home + "/") else path
    )


class MinimalTui(TextualApp):
    """The terminal UI, driven through a :class:`~minimal.core.host.Host`."""

    TITLE = "minimal"

    BINDINGS = [
        Binding("escape", "interrupt", "Interrupt turn", show=False, id="interrupt"),
        Binding("ctrl+b", "toggle_sidebar", "Toggle sidebar", show=False, id="toggle_sidebar"),
        Binding("shift+tab", "cycle_mode", "Cycle mode", show=False, priority=True, id="cycle_mode"),
    ]

    COMMANDS = TextualApp.COMMANDS | {SlashCommands}  # the palette (ctrl+p) lists the slash commands too

    CSS = """
    #body { height: 1fr; }
    #main { width: 1fr; }
    #transcript { height: 1fr; padding: 0 1; scrollbar-size-vertical: 1; }
    #top, #bottom, #footer { height: auto; }
    #left, #sidebar { width: 36; padding: 0 1; display: none; scrollbar-size-vertical: 1; }
    #left { border-right: solid $border-muted; }
    #sidebar { border-left: solid $border-muted; }
    #sidebar.-left { border-left: none; border-right: solid $border-muted; }
    #left.-has-widgets, #sidebar.-has-widgets { display: block; }
    #left.-collapsed, #sidebar.-collapsed, #sidebar.-hidden { display: none; }

    Header { height: auto; padding: 1 1 0 1; }
    Header.-align-center Static { text-align: center; }
    Header.-align-right Static { text-align: right; }
    Header .logo, Header .wordmark { text-wrap: nowrap; text-overflow: clip; }
    Header .wordmark { margin-bottom: 1; }
    .user { background: $user-message-bg; padding: 1 2; margin-top: 1; }
    Markdown.assistant { padding: 0 1; margin-top: 1; }
    Markdown.assistant MarkdownBlock:dark > .code_inline,
    Markdown.assistant MarkdownBlock:light > .code_inline { background: $surface; color: $md-code; }
    Markdown.assistant MarkdownFence { background: $surface; }
    Markdown.assistant MarkdownBullet { color: $accent; }
    .tool { padding: 1 2; margin-top: 1; }
    .tool.-pending { background: $tool-pending-bg; }
    .tool.-success { background: $tool-success-bg; }
    .tool.-error { background: $tool-error-bg; }
    .thinking { padding: 0 1; margin-top: 1; }
    .output { color: $foreground 80%; padding: 0 1; margin-top: 1; }
    .error { color: $error; background: $tool-error-bg; padding: 0 2; margin-top: 1; }
    .-marked { border-left: thick $accent; }

    #working { height: 1; padding: 0 2; margin-top: 1; display: none; }
    #working.-busy { display: block; }
    #composer {
        height: auto; margin-top: 1;
        border-top: solid $border-muted; border-bottom: solid $border-muted;
    }
    #composer:focus-within { border-top: solid $border-blue; border-bottom: solid $border-blue; }
    #prompt-glyph { width: 3; padding: 0 1; color: $accent; text-style: bold; }
    #prompt { border: none; height: 1; padding: 0; background: transparent; }
    #prompt:focus { border: none; }
    #prompt .text-area--placeholder { color: $dim; }
    #statusline { height: 1; background: $status-bg; }
    #status-left { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
    #status-right { width: auto; color: $dim; padding: 0 1 0 2; }

    MinimalTui.-compact Header { padding: 0 1; }
    MinimalTui.-compact Header .wordmark { margin-bottom: 0; }
    MinimalTui.-compact .user { padding: 0 2; margin-top: 0; }
    MinimalTui.-compact Markdown.assistant { margin-top: 0; }
    MinimalTui.-compact .tool { padding: 0 2; margin-top: 0; }
    MinimalTui.-compact .thinking, MinimalTui.-compact .output, MinimalTui.-compact .error { margin-top: 0; }
    MinimalTui.-compact #working, MinimalTui.-compact #composer { margin-top: 0; }
    """

    def __init__(self, host: Host, theme_name: str | None = None) -> None:
        super().__init__()
        self.host = host
        self.sync_themes(theme_name)
        self.ui_thread: int | None = None
        self.pending_modals: set[threading.Event] = set()  # workers waiting for a dialog's answer (quitting wakes them)
        self.message_widgets: dict[int, Widget] = {}  # message index → the transcript block that shows its text
        self.tool_widgets: dict[str, ToolBlock] = {}  # tool call id → its block (a tool message maps through it)
        self.marks: dict[int, str] = {}  # message index → label (ctx.transcript.mark)
        self.assistant: Markdown | None = None
        self.thinking: ThinkingBlock | None = None  # the reasoning being streamed
        self.tool_drafts: dict[str, ToolDraft] = {}  # tool call id → the block of a call the model is still writing
        # What was streamed and not drawn yet (queue_stream): (kind, key, chunk), kind "text", "thinking" or "tool" and
        # key the (id, name) of a tool call.
        self.text_pending: list[tuple[str, tuple[str, str], str]] = []
        self.text_index = 0  # the index the reply being streamed will have in the session's messages
        self.text_scheduled = False  # a flush_text is on its way: later chunks share it
        self.text_lock = threading.Lock()  # guards the three above
        self.text_drawing = asyncio.Lock()  # one drain_text at a time, so chunks are drawn in order
        self.tool_blocks: dict[str, ToolBlock] = {}
        self.output_block: Static | None = None
        self.output_buffer: list[str] = []
        self.output_stderr = False
        self.ext_widgets: list[tuple[str, Widget]] = []
        status = host.status()
        self.shown_session = (status.session_id, status.truncations)
        self.progress_text: str | None = None  # what ctx.progress last set, shown by refresh_working
        self.busy_since = 0.0
        self.busy = False  # a turn or command is running: the prompt is locked
        self.in_turn = False  # a model turn, not a slash command, is running: esc interrupts it
        self.announced_theme: ThemeInfo | None = None  # the theme the last theme_change (or the mount) reported
        self._invalidate_lock = threading.Lock()
        self._invalidate_pending = False  # an invalidate() redraw is scheduled: later calls share it
        self.status_errors: set[str] = set()  # status segments whose error was already shown
        self.renderer_errors: set[str] = set()  # renderer kinds whose error was already shown
        self.completion_errors: set[str] = set()  # commands whose completion error was already shown
        self.focus_reported = False  # the terminal reported a focus change at least once: app_focus can be trusted
        self.busy = False  # a turn or command is running: the prompt is locked
        self.ext_keys: list[KeybindingSpec] = []  # the extension keybindings apply_keys bound, by action index
        self.terminal_active = False  # the interface is suspended for a terminal command or key (run_in_terminal)
        self.terminal_blocks: list[tuple[str, str]] = []  # what ctx.show sent meanwhile: drawn on resume
        self.terminal_lock = threading.Lock()
        self.held_focus: Widget | None = None  # the extension widget that asked to keep the focus (focus_ext_widget)
        self.user_css: tuple[str, str] | None = None  # where the stylesheet of ui.css was added, if one was
        self.ext_css: list[tuple[str, str]] = []  # where the extensions' stylesheets (register_css) were added

    @property
    def cwd(self) -> str:
        """The working directory (tool paths and git status are relative to it)."""
        return self.host.status().cwd

    def compose(self) -> ComposeResult:
        with Horizontal(id="body"):
            yield VerticalScroll(id="left")
            with Vertical(id="main"):
                yield Vertical(id="top")
                with VerticalScroll(id="transcript"):
                    yield Header(self.host)
                yield Vertical(id="bottom")
                yield Static(id="working")
                yield ComposerPanel(self.host, self.report_completion_error)
                with Horizontal(id="statusline"):
                    yield Static(id="status-left")
                    yield Static(id="status-right")
                yield Vertical(id="footer")
            yield VerticalScroll(id="sidebar")

    async def on_mount(self) -> None:
        self.ui_thread = threading.get_ident()
        self.begin_capture_print(self, stdout=True, stderr=True)
        frontend = TuiFrontend(self)
        self.host.attach(frontend)
        self.announced_theme = self.host.ctx.theme
        self.theme_changed_signal.subscribe(self, lambda _theme: self.announce_theme())
        self.host.register_command(
            "theme",
            theme_command(frontend),
            "pick the colour theme, or switch: /theme <name>",
            complete=lambda args, ctx: [n for n in frontend.themes()[0] if n.startswith(args)],
        )
        self.spinner = self.set_interval(0.08, self.refresh_working, pause=True)
        problems = self.apply_ui()
        self.refresh_css(animate=False)
        await self.remount_widgets()
        pending = self.replay_history()
        if pending is not None:
            await pending
        for e in self.host.extension_errors:
            self.show_error(f"[extension] could not load {e}")
        for warning in self.host.extension_problems:
            self._add(Static(Content.assemble((theme.WARNING, "$warning"), f" [extension] {warning}"), classes="output"))
        for problem in problems:
            self.show_error(f"[ui] {problem}")
        if notice := self.host.untrusted_notice():
            self._add(Static(Content.assemble((theme.WARNING, "$warning"), f" {notice}"), classes="output"))
        self.refresh_status()
        self.query_one("#prompt", Composer).focus()
        self.host.begin()
        self.call_after_refresh(self.host.warm_up)

    def on_unmount(self) -> None:
        self.host.stop_git()
        for waiting in list(self.pending_modals):  # release the workers waiting for an answer
            waiting.set()

    # --- transcript ----------------------------------------------------------

    def _add(self, widget: Widget) -> Any:
        """Append ``widget`` to the transcript; returns the mount awaitable."""
        self.call_after_refresh(self._follow)
        return self.query_one("#transcript", VerticalScroll).mount(widget)

    def _follow(self) -> None:
        """Keep the transcript scrolled to the bottom once it overflows.

        Anchoring earlier would bottom-align short content; until it fills the
        screen, the conversation grows from the top.
        """
        transcript = self.query_one("#transcript", VerticalScroll)
        if not transcript.is_anchored and transcript.max_scroll_y > 0:
            transcript.anchor()

    def replay_history(self) -> Any:
        """Draw the current session's last :data:`REPLAY_LIMIT` messages in the transcript.

        Returns the mount awaitable, or ``None`` if there is nothing to draw.
        """
        messages = self.host.messages
        hidden = max(0, len(messages) - REPLAY_LIMIT)
        self.message_widgets.clear()
        self.tool_widgets.clear()
        self.marks = {i: label for i, label in self.marks.items() if i < len(messages)}
        preview = self.preview_lines()
        widgets: list[Widget] = []
        if hidden:
            widgets.append(Static(f"… {hidden} earlier messages not shown", classes="output"))
        blocks: dict[str, ToolBlock] = {}
        for index, message in enumerate(messages[hidden:], hidden):
            content = message["content"]
            if isinstance(content, str):
                body, attached = split_attachments(content)
                user = Static(body, markup=False, classes="user")
                self.message_widgets[index] = user
                widgets.append(user)
                if attached:
                    widgets.append(Static(f"attached {', '.join(attached)}", markup=False, classes="output"))
                continue
            for block in content:
                kind = block.get("type")
                if kind == "text" and message["role"] == "user":  # with pictures, or sent during the turn
                    body, attached = split_attachments(block["text"])
                    user = Static(body, markup=False, classes="user")
                    self.message_widgets.setdefault(index, user)
                    widgets.append(user)
                    if attached:
                        widgets.append(Static(f"attached {', '.join(attached)}", markup=False, classes="output"))
                elif kind == "image" and message["role"] == "user":
                    widgets.append(Static(f"attached {image_summary(block)}", markup=False, classes="output"))
                elif kind == "thinking" and block.get("thinking", "").strip():
                    widgets.append(ThinkingBlock(block["thinking"], done=True))
                elif kind == "text" and message["role"] == "assistant":
                    text = TranscriptMarkdown(block["text"], classes="assistant")
                    self.message_widgets.setdefault(index, text)
                    widgets.append(text)
                elif kind == "tool_use":
                    blocks[block["id"]] = ToolBlock(block, self.cwd, self._tool_renderer(block), preview)
                    self.tool_widgets[block["id"]] = blocks[block["id"]]
                    widgets.append(blocks[block["id"]])
                elif kind == "tool_result" and block["tool_use_id"] in blocks:
                    blocks[block["tool_use_id"]].finish(block)
        self.sync_marks()
        if not widgets:
            return None
        self.call_after_refresh(self._follow)
        return self.query_one("#transcript", VerticalScroll).mount(*widgets)

    def preview_lines(self) -> int:
        """Lines of a tool result shown before the fold (``ui.preview_lines``)."""
        return ui_setting(self.host, "preview_lines", PREVIEW_LINES)

    def widget_for_message(self, index: int) -> Widget | None:
        """The transcript block that shows ``ctx.messages[index]``: the block of its text, else (a message of tool
        calls or tool results) the block of its first tool call. ``None`` for a message with no block (before the
        :data:`REPLAY_LIMIT` window, or one that shows nothing)."""
        widget = self.message_widgets.get(index)
        if widget is not None:
            return widget
        messages = self.host.messages
        if not 0 <= index < len(messages) or isinstance(messages[index]["content"], str):
            return None
        for block in messages[index]["content"]:
            tool_id = block.get("id") if block.get("type") == "tool_use" else block.get("tool_use_id")
            if tool_id in self.tool_widgets:
                return self.tool_widgets[tool_id]
        return None

    def sync_marks(self) -> None:
        """Give the ``-marked`` class to the blocks of the marked messages, and take it from the others."""
        marked = {id(w) for i in self.marks if (w := self.widget_for_message(i)) is not None}
        for block in (*self.message_widgets.values(), *self.tool_widgets.values()):
            block.set_class(id(block) in marked, "-marked")
            block.tooltip = None
        for index, label in self.marks.items():
            if label and (target := self.widget_for_message(index)) is not None:
                target.tooltip = label

    def mark_message(self, index: int, label: str) -> None:
        """Mark ``ctx.messages[index]`` (``ctx.transcript.mark``)."""
        self.marks[index] = label
        self.sync_marks()

    def unmark_message(self, index: int | None) -> None:
        """Drop the mark of ``ctx.messages[index]``, or every mark when ``index`` is ``None``."""
        if index is None:
            self.marks.clear()
        else:
            self.marks.pop(index, None)
        self.sync_marks()

    def scroll_to_message(self, index: int) -> bool:
        """Scroll the transcript to the block of ``ctx.messages[index]``; ``False`` if it has none."""
        widget = self.widget_for_message(index)
        if widget is None or not widget.is_attached:
            return False
        transcript = self.query_one("#transcript", VerticalScroll)
        transcript.anchor(False)  # stay where the user jumped to while the turn goes on
        self.call_after_refresh(transcript.scroll_to_widget, widget, animate=False, top=True)
        return True

    def show_error(self, text: str) -> Any:
        return self._add(Static(Content(f"{theme.ERROR} {text}"), classes="error"))

    def add_block(self, text: str, kind: str = "output") -> Any:
        """Append a block of ``text`` to the transcript, drawn as command output (``kind`` ``"output"``) or as an
        error (``"error"``); what ``ctx.show`` sends. Returns the mount awaitable."""
        self.close_stream_blocks()  # the model's next text starts a block below this one
        return self._add(Static(text.rstrip("\n"), markup=False, classes="error" if kind == "error" else "output"))

    def defer_block(self, text: str, kind: str) -> bool:
        """Hold ``text`` until the interface is back if it is suspended for a terminal command or key
        (:meth:`run_in_terminal`); returns whether it did. Safe from any thread: if not, the caller draws it."""
        with self.terminal_lock:
            if self.terminal_active:
                self.terminal_blocks.append((text, kind))
            return self.terminal_active

    def on_print(self, event: events.Print) -> None:
        """Show printed text (command output, extension messages) as an output block."""
        found = self.query("#transcript")
        transcript = found.first(VerticalScroll) if found else None
        if transcript is None or not transcript.is_attached:
            # Before the interface is composed or while it is torn down (a worker that prints as the app quits): there
            # is no transcript to draw in, and raising here would crash the app, so the text goes to the real streams.
            print(event.text, end="", file=sys.__stderr__ if event.stderr else sys.__stdout__, flush=True)
            return
        last = transcript.children[-1] if transcript.children else None
        if (
            self.output_block is None
            or last is not self.output_block
            or self.output_stderr != event.stderr
        ):
            self.output_block = Static(
                "", markup=False, classes="error" if event.stderr else "output"
            )
            self.output_buffer = []
            self.output_stderr = event.stderr
            self._add(self.output_block)
        self.output_buffer.append(event.text)
        self.output_block.update("".join(self.output_buffer).rstrip("\n"))

    def queue_text(self, chunk: str) -> None:
        """Take a chunk of the reply's text (:meth:`queue_stream`)."""
        self.queue_stream("text", ("", ""), chunk)

    def queue_stream(self, kind: str, key: tuple[str, str], chunk: str) -> None:
        """Take a chunk of the streamed reply, from any thread, without waiting for it to be drawn: the chunks that
        arrive between two redraws (:meth:`flush_text`) are drawn together. ``kind`` is ``"text"``, ``"thinking"`` or
        ``"tool"`` (the input of the tool call ``key``: its id and name)."""
        with self.text_lock:
            self.text_pending.append((kind, key, chunk))
            self.text_index = len(self.host.messages)  # the reply is appended when it ends
            if self.text_scheduled:
                return
            self.text_scheduled = True
        self.call_later(self.flush_text)

    async def flush_text(self) -> None:
        """Draw the queued text and come back later for more, until none arrived in between."""
        started = time.monotonic()
        if not await self.drain_text():
            with self.text_lock:
                if not self.text_pending:
                    self.text_scheduled = False
                    return
        cost = time.monotonic() - started
        self.set_timer(min(TEXT_MAX_INTERVAL, max(TEXT_INTERVAL, TEXT_IDLE_RATIO * cost)), self.flush_text)

    async def drain_text(self) -> bool:
        """Draw what is queued now; ``False`` if there was nothing. Whatever goes below it waits for this first."""
        async with self.text_drawing:
            with self.text_lock:
                pending, index = self.text_pending, self.text_index
                self.text_pending = []
            if not pending:
                return False
            for (kind, key), pieces in itertools.groupby(pending, key=lambda p: p[:2]):
                chunk = "".join(piece[2] for piece in pieces)
                if kind == "text":
                    await self._draw_text(chunk, index)
                elif kind == "thinking":
                    await self._draw_thinking(chunk)
                else:
                    await self._draw_draft(key, chunk)
            self.call_after_refresh(self._follow)
            return True

    async def _draw_text(self, text: str, index: int) -> None:
        # Mount first: Markdown resets its source on mount, which would drop an earlier append.
        if self.assistant is None:
            self.close_stream_blocks()
            self.assistant = TranscriptMarkdown("", classes="assistant")
            self.message_widgets[index] = self.assistant
            await self._add(self.assistant)
        await self.assistant.append(text)

    async def _draw_thinking(self, text: str) -> None:
        if self.thinking is None:
            self.close_stream_blocks()
            self.thinking = ThinkingBlock()
            await self._add(self.thinking)
        self.thinking.feed(text)

    async def _draw_draft(self, key: tuple[str, str], chunk: str) -> None:
        call_id, name = key
        draft = self.tool_drafts.get(call_id)
        if draft is None:
            self.close_stream_blocks()
            draft = self.tool_drafts[call_id] = ToolDraft(name)
            await self._add(draft)
        draft.feed(chunk)

    def close_stream_blocks(self) -> None:
        """End the text and the reasoning being streamed: what comes next goes in a new block, below."""
        self.assistant = None
        if self.thinking is not None:
            self.thinking.finish()
            self.thinking = None

    def drop_drafts(self) -> None:
        """Take away the tool calls that were being written and will not run (:meth:`Frontend.request_start`)."""
        self.close_stream_blocks()
        for draft in self.tool_drafts.values():
            draft.remove()
        self.tool_drafts.clear()

    def show_user(self, line: str, message: Expansion) -> Widget:
        """Draw a message of the user's and a note of what was attached to it; returns the message's block."""
        self.close_stream_blocks()
        user = Static(line, markup=False, classes="user")
        self._add(user)
        if notes := message.notes():
            self._add(Static("\n".join(notes), markup=False, classes="output"))
        return user

    def show_steered(self, message: Expansion) -> None:
        """A message sent during the turn reached the model: draw it where it did."""
        self.show_user(split_attachments(message.text)[0], message)
        self.refresh_queued()

    def show_tool_call(self, call: dict) -> Any:
        self.close_stream_blocks()
        block = ToolBlock(call, self.cwd, self._tool_renderer(call), self.preview_lines())
        self.tool_blocks[call["id"]] = block
        self.tool_widgets[call["id"]] = block
        draft = self.tool_drafts.pop(call["id"], None)
        if draft is None:
            mounted = self._add(block)
        else:
            self.call_after_refresh(self._follow)
            mounted = self.query_one("#transcript", VerticalScroll).mount(block, before=draft)
            draft.remove()
        self.refresh_live({"kind": "tool_call", "call": call})
        return mounted

    def show_tool_result(self, call: dict, result: dict) -> None:
        block = self.tool_blocks.pop(call["id"], None)
        if block is not None:
            block.finish(result)
            self.call_after_refresh(self._follow)
        self.refresh_live({"kind": "tool_result", "call": call, "result": result})

    def end_turn(self, error: str | None) -> Any:
        self.drop_drafts()
        self.tool_blocks.clear()
        if error:
            return self.show_error(f"Error: {error}")
        return None

    # --- extension themes and widgets ----------------------------------------

    def sync_themes(self, prefer: str | None = None) -> None:
        """Offer the built-in theme plus the ones extensions registered, and nothing else.

        Textual's own themes are dropped: they lack the UI's CSS variables.
        Switches to ``prefer`` if offered, and to the default if the current theme is gone.
        """
        wanted = theme.available(self.host.themes)
        for t in wanted.values():
            self.register_theme(t)
        if prefer in wanted:
            self.theme = prefer
        elif self.theme not in wanted:
            self.theme = theme.DEFAULT
        for name in set(self.available_themes) - set(wanted):
            self.unregister_theme(name)

    async def extensions_reloaded(self) -> None:
        """Pick up the reloaded registry and settings: themes (an edited one repaints), the ``ui.*`` settings, the
        widgets and the header (logo and extensions list)."""
        self.sync_themes()
        self.completion_errors.clear()
        problems = self.apply_ui()
        self.refresh_css(animate=False)
        await self.remount_widgets()
        self._render_status()
        for block in self.query(ToolBlock):
            block.set_preview_lines(self.preview_lines())
        for header in self.query(Header):
            await header.recompose()
        for problem in problems:
            self.show_error(f"[ui] {problem}")
        self.announce_theme()

    def apply_ui(self) -> list[str]:
        """Apply the ``ui.*`` settings of the last reload except the widget layout (:meth:`remount_widgets`):
        density, sidebar side and width, prompt glyph and placeholder, keys and the user stylesheet.

        Returns:
            What the user asked for that could not be done, one line each.
        """
        settings = self.host.settings
        self.set_class(settings.ui_density == "compact", "-compact")
        body, main = self.query_one("#body"), self.query_one("#main")
        left, sidebar = self.query_one("#left"), self.query_one("#sidebar")
        sidebar.set_class(settings.ui_sidebar == "left", "-left")
        sidebar.set_class(settings.ui_sidebar == "hidden", "-hidden")
        order = list(body.children)
        if settings.ui_sidebar == "left" and order.index(sidebar) > order.index(main):
            body.move_child(sidebar, before=main)
        elif settings.ui_sidebar != "left" and order.index(sidebar) < order.index(main):
            body.move_child(sidebar, after=main)
        for bar in (left, sidebar):
            if settings.ui_sidebar_width is None:
                bar.styles.clear_rule("width")
            else:
                bar.styles.width = settings.ui_sidebar_width
        glyph = self.query_one("#prompt-glyph", Static)
        custom = settings.ui_prompt_glyph
        glyph.update(Content(custom or theme.PROMPT))
        if custom:
            glyph.styles.width = len(custom) + 2
        else:
            glyph.styles.clear_rule("width")
        self.query_one("#prompt").placeholder = settings.ui_placeholder or PLACEHOLDER  # type: ignore[attr-defined]
        return [*self.host.layout().problems, *self.apply_keys(), *self.apply_extension_css(), *self.apply_css()]

    def apply_keys(self) -> list[str]:
        """Bind the built-in actions and the extensions' keybindings to the keys :meth:`Host.key_map` gives them,
        dropping the previous ones. Returns the key problems."""
        bound, problems = self.host.key_map()
        for key, bindings in list(self._bindings.key_to_bindings.items()):
            kept = [b for b in bindings if b.id not in KEY_ACTIONS and not (b.id or "").startswith(EXT_KEY_ID)]
            if kept:
                self._bindings.key_to_bindings[key] = kept
            else:
                del self._bindings.key_to_bindings[key]
        self.ext_keys = []
        for item in bound:
            if item.key is None:
                continue
            if item.spec is None:
                binding = Binding(
                    item.key, item.id, item.description, show=False, priority=item.id in PRIORITY_ACTIONS, id=item.id
                )
            else:
                binding = Binding(
                    item.key, f"ext_key({len(self.ext_keys)})", item.description or item.spec.label,
                    show=item.spec.show, priority=True, id=f"{EXT_KEY_ID}{len(self.ext_keys)}",
                )  # fmt: skip
                self.ext_keys.append(item.spec)
            self._bindings._add_binding(binding)
        self.refresh_bindings()
        return problems

    def _add_css(self, css: str, location: tuple[str, str]) -> str | None:
        """Add ``css`` as a stylesheet source at ``location``, unless it does not parse: then the reason, one line."""
        try:
            probe = Stylesheet(variables=self.get_css_variables())
            probe.add_source(css, read_from=location)
            probe.parse()
        except Exception as e:
            return _css_problem(e)
        self.stylesheet.add_source(css, read_from=location)
        return None

    def apply_extension_css(self) -> list[str]:
        """Use the stylesheets extensions registered with ``register_css`` (and drop the ones used before). One that does
        not parse is reported and ignored. They come before ``ui.css``, so the user's rules win ties. The caller
        refreshes the CSS."""
        for location in self.ext_css:
            self.stylesheet.source.pop(location, None)
        self.ext_css = []
        problems = []
        for spec in self.host.css.values():
            location = (f"extension:{spec.id}", "")
            if (problem := self._add_css(spec.css, location)) is None:
                self.ext_css.append(location)
            else:
                problems.append(f"{spec.id}: stylesheet was not applied: {problem}")
        return problems

    def apply_css(self) -> list[str]:
        """Use the stylesheet ``ui.css`` names (or stop using the one used before). A file that cannot be read or
        parsed is reported and ignored: the UI keeps its own styles. The caller refreshes the CSS."""
        path = self.host.settings.ui_css
        if self.user_css is not None:
            self.stylesheet.source.pop(self.user_css, None)
            self.user_css = None
        if path is None:
            return []
        try:
            css = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return [f"ui.css: cannot read {path}: {e}"]
        location = (str(path), "")
        if (problem := self._add_css(css, location)) is not None:
            return [f"ui.css: {path} was not applied: {problem}"]
        self.user_css = location
        return []

    async def remount_widgets(self) -> None:
        """Replace every extension widget and panel with fresh ones, placed as :meth:`Host.layout` says."""
        layout = self.host.layout()
        self.held_focus = None  # the widgets are made again
        for area in config.UI_AREAS:
            await self.query_one(f"#{area}").remove_children()
        self.ext_widgets = []
        self.status_errors.clear()
        self.renderer_errors.clear()
        for area in config.UI_AREAS:
            container = self.query_one(f"#{area}")
            for placed in layout.in_area(area):
                try:
                    if placed.kind == "widget":
                        widget = shown = placed.spec.create(self.host.ctx)
                        if placed.title:
                            shown = Section(widget, placed.title, placed.collapsible, placed.collapsed)
                    else:
                        widget = shown = PanelView(
                            placed.spec, self.host.ctx, self.show_error, placed.title, placed.collapsed
                        )
                    if placed.height is not None:
                        widget.styles.height = placed.height
                    await container.mount(shown)
                    self.ext_widgets.append((placed.name, widget))
                except Exception as e:
                    self.show_error(f"[extension] {placed.kind} {placed.name}: {e}")
        for area in ("sidebar", "left"):
            self.query_one(f"#{area}").set_class(bool(layout.in_area(area)), "-has-widgets")
        self.refresh_widgets()

    def render_block(self, kind: str, block: dict) -> list[StyledLine] | None:
        """The lines an extension's renderer of ``kind`` draws for ``block``; ``None`` for the default drawing.

        A renderer that raises is reported once per kind (until the next reload).
        """
        spec = self.host.renderers.get(kind)
        if spec is None:
            return None
        try:
            return styled_lines(spec.render(self.host.ctx, block))
        except Exception as e:
            if kind not in self.renderer_errors:
                self.renderer_errors.add(kind)
                # Later: this may run while another widget composes, when mounting is not allowed.
                self.call_later(self.show_error, f"[extension] renderer {kind}: {e}")
            return None

    def _tool_renderer(self, call: dict) -> Callable[[dict | None], list[StyledLine] | None] | None:
        """The ``tool:<name>`` renderer for ``call`` as a function of its result (``None`` while pending), if any."""
        kind = f"tool:{call['name']}"
        if kind not in self.host.renderers:
            return None
        return lambda result: self.render_block(kind, {"kind": kind, "call": call, "result": result})

    def _call_widgets(self, method: str, *args: Any) -> None:
        """Call ``method(*args)`` on every extension widget that has it, showing any error."""
        for name, widget in self.ext_widgets:
            fn = getattr(widget, method, None)
            if not callable(fn):
                continue
            try:
                fn(*args)
            except Exception as e:
                self.show_error(f"[extension] widget {name}: {e}")

    def refresh_widgets(self) -> None:
        """Call ``refresh_state(ctx)`` on every extension widget that has it."""
        self._call_widgets("refresh_state", self.host.ctx)

    def refresh_live(self, event: dict) -> None:
        """Call ``refresh_live(ctx, event)`` on every extension widget that has it, then redraw the status line."""
        self._call_widgets("refresh_live", self.host.ctx, event)
        self._render_status()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Let the ``cycle_mode`` key cycle modes only when one is registered, no dialog is open and no turn is
        running (otherwise it still moves the focus), and extension keybindings run only when no dialog is open and
        nothing is running."""
        if action == "cycle_mode":
            return bool(self.host.modes()) and not isinstance(self.screen, ModalScreen) and not self.busy
        if action == "ext_key":
            return not isinstance(self.screen, ModalScreen) and not self.busy
        return True

    @work(thread=True, exclusive=True, group="agent")
    def action_cycle_mode(self) -> None:
        """Go to the next mode (:meth:`~minimal.core.host.Host.cycle_mode`) and show which one is current.

        It runs in a worker like a command, so a ``mode_change`` handler may ask the user a question."""
        mode = self.host.cycle_mode()
        self.call_from_thread(self.notify, f"Mode: {mode or 'none'}", timeout=2, markup=False)

    def action_toggle_sidebar(self) -> None:
        """Hide or show the sidebars (``sidebar`` and ``left`` areas)."""
        self.query_one("#sidebar").toggle_class("-collapsed")
        self.query_one("#left").toggle_class("-collapsed")

    def action_ext_key(self, index: int) -> None:
        """Run the extension keybinding ``index`` (of :attr:`ext_keys`) like a slash command: the prompt is locked and
        the function runs on a worker, so it may ask the user questions. A ``terminal`` binding runs on this thread
        with the interface suspended, like a ``terminal`` command."""
        if index >= len(self.ext_keys):
            return
        spec = self.ext_keys[index]
        self.in_turn = False
        self.set_busy(True)
        self.refresh_live({"kind": "start", "turn": False})
        if spec.terminal:
            self.run_terminal_key(spec)
        else:
            self.run_key_worker(spec)

    @staticmethod
    def _key_error(spec: KeybindingSpec, error: Exception) -> str:
        return f"[extension] key {spec.key} ({spec.id}): {error}"

    @work(thread=True, exclusive=True, group="agent")
    def run_key_worker(self, spec: KeybindingSpec) -> None:
        try:
            spec.run(self.host.ctx)
        except ExitRepl:
            self.call_from_thread(self.exit)
            return
        except Exception as e:
            self.call_from_thread(self.show_error, self._key_error(spec, e))
        self.call_from_thread(self.after_action)

    def run_terminal_key(self, spec: KeybindingSpec) -> None:
        """Run a ``terminal`` keybinding with the interface suspended; a str it returns is shown afterwards, and so is
        an error it raises (what it printed is gone)."""
        failure: list[Exception] = []

        def run() -> None:
            try:
                result = spec.run(self.host.ctx)
                if isinstance(result, str) and result.strip():
                    self.host.ctx.show(result)
            except ExitRepl:
                raise
            except Exception as e:
                failure.append(e)

        try:
            self.run_in_terminal(run)
        except ExitRepl:
            self.exit()
            return
        if failure:
            self.show_error(self._key_error(spec, failure[0]))
        self.after_action()

    def run_in_terminal(self, fn: Callable[[], Any]) -> Any:
        """Call ``fn()`` on this (the UI) thread with the interface suspended, so it can use the real terminal.

        What ``ctx.show`` sends meanwhile is drawn in the transcript once the interface is back, in order, before
        anything ``fn``'s caller does next. Returns what ``fn`` returns; lets what it raises through.
        """
        with self.terminal_lock:
            self.terminal_active = True
        try:
            with self.suspend(), _outside_event_loop():
                return fn()
        finally:
            with self.terminal_lock:
                self.terminal_active = False
                blocks, self.terminal_blocks = self.terminal_blocks, []
            for text, kind in blocks:
                self.add_block(text, kind)

    # --- focus ---------------------------------------------------------------

    def composer(self) -> Composer:
        """The prompt box, wherever a dialog may be on top."""
        return self.screen_stack[0].query_one("#prompt", Composer)

    def focus_ext_widget(self, name: str, hold: bool = False) -> bool:
        """Give the focus to the extension widget called ``name``, or to its first focusable part; with ``hold``,
        :meth:`after_action` leaves it there. Returns whether it took the focus (``False``: not shown, nothing in it
        can take focus, or a dialog is open)."""
        widget = next((w for n, w in self.ext_widgets if n == name), None)
        if widget is None or not widget.is_attached or isinstance(self.screen, ModalScreen):
            return False
        target = widget if widget.focusable else next((w for w in widget.query("*") if w.focusable), None)
        if target is None:
            return False
        self.screen.set_focus(target)
        self.held_focus = widget if hold else None
        return True

    def focus_composer(self) -> None:
        """Give the focus to the prompt box and end any hold (:meth:`focus_ext_widget`)."""
        self.held_focus = None
        self.screen_stack[0].set_focus(self.composer())

    def focus_is_held(self) -> bool:
        """Whether a widget asked to keep the focus and still has it. A hold ends here, when its widget was removed or
        the focus left it."""
        held = self.held_focus
        focused = self.focused
        if held is not None and held.is_attached and focused is not None and held in focused.ancestors_with_self:
            return True
        self.held_focus = None
        return False

    # --- status line and working indicator -----------------------------------

    def refresh_status(self) -> None:
        """Redraw the status line now, and ask the shared git poller to look again (what a turn did may have changed it)."""
        self._render_status()
        self.host.refresh_git()

    def invalidate(self) -> None:
        """Redraw the extension panels, widgets and status line soon: what ``ctx.invalidate()`` asks for.


        Safe from any thread and cheap: calls made while a redraw is already scheduled share it, and the redraw waits
        :data:`INVALIDATE_DELAY` so a burst of calls costs one.
        """
        loop = self._loop
        if loop is None:  # not running (yet, or any more)
            return
        with self._invalidate_lock:
            if self._invalidate_pending:
                return
            self._invalidate_pending = True
        try:
            asyncio.run_coroutine_threadsafe(self._redraw_invalidated(), loop)
        except RuntimeError:  # the loop closed meanwhile
            with self._invalidate_lock:
                self._invalidate_pending = False

    async def _redraw_invalidated(self) -> None:
        await asyncio.sleep(INVALIDATE_DELAY)
        with self._invalidate_lock:
            self._invalidate_pending = False
        with self._context():
            self.redraw_extensions()

    def redraw_extensions(self) -> None:
        """Redraw every extension panel, call ``refresh_state`` on the other widgets, and redraw the status line."""
        for name, widget in self.ext_widgets:
            try:
                if isinstance(widget, PanelView):
                    widget.redraw()
                elif callable(refresh := getattr(widget, "refresh_state", None)):
                    refresh(self.host.ctx)
            except Exception as e:
                self.show_error(f"[extension] widget {name}: {e}")
        self._render_status()

    def announce_theme(self) -> None:
        """After the colour theme changed (or a reload changed the current theme's colours): fire ``theme_change`` and
        redraw what extensions show, which may have read ``ctx.theme``."""
        info = self.host.ctx.theme
        if info != self.announced_theme:
            self.announced_theme = info
            self.host.theme_changed()
            self.redraw_extensions()

    def _report_status_error(self, name: str, error: Exception) -> None:
        if name not in self.status_errors:
            self.status_errors.add(name)
            self.show_error(f"[extension] status {name}: {error}")

    def _status_segment(self, placed: Placed, status: HostStatus) -> Content | None:
        """What one status segment shows now, or ``None``; a failing extension segment is skipped and reported once."""
        spec = placed.spec
        if spec is None:
            return self._builtin_segment(placed.name, status)
        try:
            value = spec.render(self.host.ctx)
        except Exception as e:
            self._report_status_error(placed.name, e)
            return None
        if value is None:
            return None
        try:
            return value if isinstance(value, Content) else to_content(styled_line(value))
        except ValueError as e:
            self._report_status_error(placed.name, e)
            return None

    def _builtin_segment(self, name: str, status: HostStatus) -> Content | None:
        """minimal's own status segment ``name`` (:data:`~minimal.core.layout.BUILTIN_SEGMENTS`), or ``None`` if it has nothing to show."""
        if name == "model":
            return Content.assemble(
                (f"{theme.MODEL} {status.model}", "$status-model"), (f"{theme.DOT}{status.provider}", "$muted")
            )
        if name == "path":
            return Content.assemble((_short_path(status.cwd), "$status-path"))
        if name == "git":
            git = self.host.ctx.git()
            if git is None:
                return None
            branch, dirty = git.branch or "detached", git.dirty
            color = "$status-git-dirty" if dirty else "$status-git-clean"
            return Content.assemble((f"{theme.BRANCH} {branch}{' *' if dirty else ''}", color))
        if name == "mode":
            return Content.assemble((f"mode {status.mode}", "$accent")) if status.mode else None
        if name == "context":
            tokens = status.context_tokens
            return Content(f"{tokens / 1000:.1f}k ctx") if tokens is not None else None
        if name == "extensions":
            return Content(f"{status.extensions} ext")
        return Content(f"session {status.session_id}")

    def _status_segments(self, layout: Layout, side: str, status: HostStatus) -> list[Content]:
        """The segments of ``side`` of the status line in order: minimal's and the extensions', less the hidden ones."""
        pieces: list[tuple[int, int, Content]] = []
        for placed in layout.segments(side):
            if (content := self._status_segment(placed, status)) is not None:
                pieces.append((placed.order, placed.seq, content))
        if side == "right" and status.untrusted:  # not a segment of its own: it must not be hidden
            warning = Content.assemble((f"{theme.WARNING} {status.untrusted} untrusted", "$warning"))
            pieces.append((99, -2, warning))
        return [content for _, _, content in sorted(pieces, key=lambda p: p[:2])]

    def _render_status(self) -> None:
        status = self.host.status()
        layout = self.host.layout()
        sep = (f" {theme.SEPARATOR} ", "$border-muted")
        parts: list[str | tuple[str, str] | Content] = [" "]
        for i, segment in enumerate(self._status_segments(layout, "left", status)):
            parts += [sep, segment] if i else [segment]
        self.query_one("#status-left", Static).update(Content.assemble(*parts))
        self.query_one("#status-right", Static).update(
            Content(theme.DOT).join(self._status_segments(layout, "right", status))
        )

    def set_busy(self, busy: bool) -> None:
        """Show the working indicator while a turn or command runs. The composer stays usable: a message sent meanwhile is queued."""
        self.busy = busy
        self.query_one("#working").set_class(busy, "-busy")
        if busy:
            self.busy_since = time.monotonic()
            self.progress_text = None
            self.refresh_working()
            self.spinner.resume()
        else:
            self.progress_text = None
            self.spinner.pause()

    def set_progress(self, text: str | None) -> None:
        """Show ``text`` after the working indicator (``None`` clears it): what ``ctx.progress`` sends."""
        self.progress_text = text
        if self.query_one("#working").has_class("-busy"):
            self.refresh_working()

    def refresh_working(self) -> None:
        elapsed = time.monotonic() - self.busy_since
        frame = theme.SPINNER[int(elapsed / 0.08) % len(theme.SPINNER)]
        parts: list[str | tuple[str, str]] = [(frame, "$accent"), " "]
        if self.in_turn and self.host.interrupting:
            parts.append(("Interrupting…", "$muted"))
        else:
            parts += [("Working…", "$muted"), (f" {elapsed:.0f}s", "$dim")]
            if self.progress_text:
                parts.append((f" · {self.progress_text}", "$muted"))
            if self.in_turn:
                parts.append((" · esc interrupts", "$dim"))
        self.query_one("#working", Static).update(Content.assemble(*parts))

    def action_interrupt(self) -> None:
        """Ask the turn in progress to stop (see :class:`~minimal.extensions.registry.TurnInterrupted`). While a widget
        holds the focus (``ctx.focus_widget(name, hold=True)``) the key that reaches here only takes the focus back to
        the prompt: press it again to interrupt."""
        if self.focus_is_held():
            self.focus_composer()
            return
        if self.in_turn and not self.host.interrupting:
            self.host.interrupt()
            self.refresh_working()

    # --- input ---------------------------------------------------------------

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        if event.value and self.submit(event.value):
            event.composer.commit(event.value)

    def on_app_focus(self) -> None:
        self.focus_reported = True

    def on_app_blur(self) -> None:
        self.focus_reported = True

    def run_slash_command(self, name: str) -> None:
        """Run ``/name`` as chosen in the command palette; a command that needs arguments is typed into the composer."""
        command = self.host.command(name)
        if command is not None and needs_args(name, command.description):
            composer = self.query_one("#prompt", Composer)
            composer.set_text(f"/{name} ")
            composer.focus()
        else:
            self.submit(f"/{name}")

    def report_completion_error(self, name: str, error: Exception) -> None:
        """Show once (until the next reload) that the completion function of ``/name`` failed."""
        if name not in self.completion_errors:
            self.completion_errors.add(name)
            self.show_error(f"[extension] /{name} completion: {error}")

    def refresh_queued(self) -> None:
        """Redraw the list of messages waiting above the composer."""
        self.query_one("#queued", QueuedView).set_messages(self.host.queued_messages())

    def submit(self, line: str) -> bool:
        """Send ``line`` as if the user typed it: a ``/command`` or a message to the model.

        While a turn or command runs, a message is queued (a turn hands it to the model with the next tool results;
        else it is sent when that ends) and a command is refused.

        Returns:
            Whether ``line`` was sent or queued.
        """
        if not line:
            return False
        if self.busy:
            if line.startswith("/"):
                self.notify(
                    "A turn is running: commands wait until it ends (esc interrupts).",
                    severity="warning",
                    timeout=3,
                    markup=False,
                )
                return False
            self.host.queue_message(line)
            self.refresh_queued()
            return True
        self.in_turn = not line.startswith("/")
        self.set_busy(True)
        self.refresh_live({"kind": "start", "turn": self.in_turn})
        if line.startswith("/"):
            cmd = self.host.command(line[1:].partition(" ")[0])
            if cmd is not None and cmd.terminal:
                try:
                    self.run_in_terminal(lambda: self.host.run_command(line))
                except ExitRepl:
                    self.exit()
                    return True
                self.after_action()
            else:
                self.run_command_worker(line)
            return True
        message = self.host.expand(line)
        self.message_widgets[len(self.host.messages)] = self.show_user(line, message)  # the turn appends it next
        self.run_turn_worker(message)
        return True

    @work(thread=True, exclusive=True, group="agent")
    def run_turn_worker(self, message: Expansion) -> None:
        self.host.submit(message)
        self.call_from_thread(self.after_action)

    @work(thread=True, exclusive=True, group="agent")
    def run_command_worker(self, line: str) -> None:
        try:
            self.host.run_command(line)
        except ExitRepl:
            self.call_from_thread(self.exit)
            return
        self.call_from_thread(self.after_action)

    def after_action(self) -> None:
        """After a turn or command: follow a session switch, refresh the status and widgets, notify, send what was queued."""
        was_turn = self.in_turn
        status = self.host.status()
        if (status.session_id, status.truncations) != self.shown_session:
            if status.session_id != self.shown_session[0]:
                self.marks.clear()  # another session: marks of message indexes mean nothing
            transcript = self.query_one("#transcript", VerticalScroll)
            transcript.remove_children()
            transcript.anchor(False)
            transcript.mount(Header(self.host))
            self.replay_history()
            self.shown_session = (status.session_id, status.truncations)
            self.close_stream_blocks()
        self.refresh_status()
        for fence in self.query(RenderedFence):  # a reply that left a fence open: draw it closed
            fence.finish()
        self.refresh_widgets()
        self.in_turn = False
        self.set_busy(False)
        if not self.focus_is_held():
            self.query_one("#prompt", Composer).focus()
        if was_turn:
            self.notify_turn_end()
        self.submit_queued()

    def notify_turn_end(self) -> None:
        """Ring the bell or send the OSC 9 notification (``ui.notify``) if the turn that just ended was long
        (``ui.notify_after``) and the terminal is in the background. A terminal that never reports its focus counts as
        in the background."""
        mode = ui_setting(self.host, "notify", "off")
        elapsed = time.monotonic() - self.busy_since
        if mode == "off" or elapsed < ui_setting(self.host, "notify_after", DEFAULT_AFTER):
            return
        if self.host.queued_messages() or (self.focus_reported and self.app_focus):
            return
        self.write_terminal(sequence(mode, elapsed))

    def notify_waiting(self) -> None:
        """Ring the bell or send the OSC 9 notification (``ui.notify``) because a dialog just opened during a turn and
        the terminal is in the background: the agent is blocked until the user answers. ``ui.notify_after`` does not
        apply. Slash-command dialogs do not notify."""
        mode = ui_setting(self.host, "notify", "off")
        if mode == "off" or not self.in_turn or (self.focus_reported and self.app_focus):
            return
        self.write_terminal(waiting_sequence(mode))

    def write_terminal(self, data: str) -> bool:
        """Write escape sequences straight to the terminal through Textual's driver; ``False`` without a driver."""
        if self._driver is None:
            return False
        self._driver.write(data)
        return True

    def submit_queued(self) -> None:
        """Send the next queued message (the user's, or an extension's with ``ctx.queue_user_message``), unless a
        turn or command is running."""
        if not self.busy and (queued := self.host.next_queued()) is not None:
            self.submit(queued)
        self.refresh_queued()


def run_tui(host: Host) -> None:
    """Run the terminal UI until the user quits; remember the theme picked with /theme or ctrl+p in ~/.minimal/settings.json."""
    tui = MinimalTui(host, host.settings.theme)
    started = tui.theme
    tui.run()
    if tui.theme != started:
        try:
            config.update_global({"theme": tui.theme})
        except (OSError, ValueError) as e:
            print(f"Theme not saved: {e}", file=sys.stderr)
