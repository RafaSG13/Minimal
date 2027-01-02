"""Runs minimal for its terminal interface: the :class:`~minimal.core.app.Frontend` that speaks :mod:`minimal.ui.protocol`.

Threads:

- The **main** thread takes what the interface sends, one message at a time (:meth:`Bridge.run`), and owns what is
  running (:attr:`Bridge.busy`). Commands that need the real terminal run on it, with the interface suspended.
- A **worker** thread runs each turn, command and key, so the main thread can take an answer or an interrupt meanwhile.
- The **painter** thread runs the code of extensions that draws (panels, status segments, renderers), one call at a time,
  so an extension never draws from two threads at once, and a slow one does not hold up the keyboard.

Anything printed while the interface is up goes to the transcript.
"""

from __future__ import annotations

import contextlib
import io
import hashlib
import itertools
import json
import queue
import shutil
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

from minimal import __version__, config, glyphs
from minimal.core.app import ConsoleFrontend, ExitRepl, console_terminal_write
from minimal.core.history import DEFAULT_SIZE, PromptHistory, history_path
from minimal.core.host import Host, HostStatus
from minimal.core.layout import Placed
from minimal.core.mentions import Expansion, split_attachments
from minimal.extensions import palette
from minimal.extensions.components import Click, component_of
from minimal.extensions.loader import INTERFACE
from minimal.extensions.registry import KeybindingSpec, PanelSpec, StyledLine, styled_line, styled_lines
from minimal.providers.base import image_summary
from minimal.ui import completion, protocol, view
from minimal.ui.notify import DEFAULT_AFTER, sequence, waiting_sequence
from minimal.ui.paste import clipboard_picture, dropped_picture

REPLAY_LIMIT = 200
"""Most messages of a resumed session sent to the interface."""

PREVIEW_LINES = 8
"""Lines of a tool call's body shown before the fold, when ``ui.preview_lines`` is not set."""

COMPOSER_LINES = 8
"""Rows the prompt grows to before it scrolls, when ``ui.composer_max_lines`` is not set."""

PLACEHOLDER = "Message, or / for commands"
"""The prompt's hint (``ui.placeholder`` replaces it)."""

INVALIDATE_DELAY = 0.03
"""Seconds a redraw asked for with ``ctx.invalidate()`` waits, so that a burst of calls costs one redraw."""

QUIT_TIMEOUT = 3.0
"""Seconds the running turn or command gets to stop and save the session when the user quits."""


class Channel:
    """JSON messages over a socket, plus functions to run on the main thread, in one queue."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._lock = threading.Lock()
        self._queue: queue.SimpleQueue[dict | Callable[[], Any] | None] = queue.SimpleQueue()
        threading.Thread(target=self._read, name="minimal-ui-read", daemon=True).start()

    def _read(self) -> None:
        with self._sock.makefile("r", encoding="utf-8") as lines:
            try:
                for line in lines:
                    self._queue.put(json.loads(line))
            except (OSError, ValueError):  # the interface died, maybe in the middle of a line
                pass
        self._queue.put(None)

    def send(self, message: Mapping[str, Any]) -> None:
        """Send ``message``, from any thread. An interface that is gone is noticed by :meth:`next`."""
        data = json.dumps(message).encode() + b"\n"  # ASCII: a file name that is not UTF-8 survives as an escape
        with self._lock:
            with contextlib.suppress(OSError):
                self._sock.sendall(data)

    def post(self, fn: Callable[[], Any]) -> None:
        """Have the main thread call ``fn`` after what is already queued."""
        self._queue.put(fn)

    def next(self) -> dict | Callable[[], Any] | None:
        """The next message or function, waiting for it; ``None`` once the interface is gone."""
        return self._queue.get()

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)  # the reader holds the socket open: close alone would not end it
        self._sock.close()


class Painter:
    """The thread that runs the drawing code of extensions."""

    def __init__(self) -> None:
        self._queue: queue.Queue[Callable[[], Any] | None] = queue.Queue()
        self._timers: dict[str, tuple[float, float, Callable[[], Any]]] = {}  # name -> (next time, interval, function)
        self._thread = threading.Thread(target=self._run, name="minimal-painter", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while True:
            due = min((when for when, _, _ in self._timers.values()), default=None)
            try:
                fn = self._queue.get(timeout=None if due is None else max(0.0, due - time.monotonic()))
            except queue.Empty:
                now = time.monotonic()
                for name, (when, interval, tick) in list(self._timers.items()):
                    if when <= now:
                        self._timers[name] = (now + interval, interval, tick)
                        tick()
                continue
            if fn is None:
                return
            try:
                fn()
            except Exception as e:  # minimal's own mistake: without this thread nothing would be drawn again
                print(f"{type(e).__name__}: {e}", file=sys.stderr)

    def post(self, fn: Callable[[], Any]) -> None:
        """Call ``fn`` on the painter thread, later."""
        self._queue.put(fn)

    def call(self, fn: Callable[[], Any]) -> Any:
        """Call ``fn`` on the painter thread and return its result; ``fn`` must not raise."""
        if threading.current_thread() is self._thread:
            return fn()
        done = threading.Event()
        result: list[Any] = []

        def run() -> None:
            try:
                result.append(fn())
            finally:
                done.set()

        self._queue.put(run)
        done.wait()
        return result[0] if result else None

    def every(self, timers: Mapping[str, tuple[float, Callable[[], Any]]]) -> None:
        """Replace the timers: ``name -> (seconds, function)``. Call it on the painter thread."""
        now = time.monotonic()
        self._timers = {name: (now + seconds, seconds, fn) for name, (seconds, fn) in timers.items()}

    def stop(self) -> None:
        self._queue.put(None)


class _Printed(io.TextIOBase):
    """``sys.stdout`` or ``sys.stderr`` while the interface is up."""

    def __init__(self, bridge: Bridge, stderr: bool) -> None:
        self._bridge = bridge
        self._stderr = stderr

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if text:
            self._bridge.printed(text, self._stderr)
        return len(text)


LOOKS = ("read", "grep", "glob")
"""Tools that only look: their calls take one line, and a click shows the result."""

_NOTHING_SENT = object()
"""What no panel draws, so the first drawing is always sent: the interface may still show an older one."""


class _PanelView:
    """A panel: its spec, what was last sent, and whether it failed (then it stays hidden until the next reload)."""

    def __init__(self, spec: PanelSpec) -> None:
        self.spec = spec
        self.failed = False
        self.sent: Any = _NOTHING_SENT
        self.actions: dict[str, Click] = {}  # what the buttons of the last drawing call


def _short_path(path: str) -> str:
    """``path`` with the home directory written as ``~``."""
    home = str(Path.home())
    return "~" + path[len(home) :] if path == home or path.startswith(home + "/") else path


class _DrawnText:
    """A text block with parts an extension may draw: the parts, and what was last sent of it."""

    def __init__(self, source: str) -> None:
        self.pieces = view.split_markdown(source)
        self.sent: list[str | list[protocol.Styled] | protocol.Node] | None = None


class Bridge:
    """Shows minimal through the interface at the other end of ``channel`` and does what the user asks there."""

    def __init__(self, host: Host, channel: Channel) -> None:
        self.host = host
        self.channel = channel
        self.painter = Painter()
        self.main_thread = threading.get_ident()
        self.theme = host.settings.theme if host.settings.theme in self.themes()[0] else palette.DEFAULT
        self.busy = False  # a turn, command or key is running
        self.in_turn = False  # ... and it is a turn: esc interrupts it
        self.running = False  # the interface is up
        self.suspended = False  # ... but a command has the terminal
        self.quitting = False  # the user asked to
        self.over = False  # quitting, or the interface went away: there is nobody to ask
        self.busy_since = 0.0
        self.progress_text: str | None = None
        self.focused: bool | None = None  # the terminal's focus; None until it reports one
        self.prompts = PromptHistory(history_path(host.status().cwd), self._setting("history_size", DEFAULT_SIZE))
        self._worker: threading.Thread | None = None
        self._colors: dict = {}  # the theme as last sent
        self._draft = ""
        self._history_failed = False
        self._keys: dict[str, KeybindingSpec] = {}
        self._panels: dict[str, _PanelView] = {}
        self._views: dict[str, _PanelView] = {}  # what fills the screen (ctx.ui.view)
        self._scratch: str | None = None  # the folder with the copies of ui.tsx files the interface loads
        self._reported: set[str] = set()  # failures of extensions' drawing code already shown since the last reload
        self._invalidated = threading.Event()
        self._dialogs: dict[int, tuple[threading.Event, list[Any]]] = {}  # open ones: id -> (answered, [the answer])
        self._previews: dict[int, tuple[Callable[[str], str] | None, Callable[[str], Any] | None]] = {}
        self._completion_wanted = 0
        self._actions: queue.SimpleQueue[tuple[str, Callable[[], Any]]] = queue.SimpleQueue()
        self._completions: queue.SimpleQueue[dict] = queue.SimpleQueue()
        # The transcript as the interface has it. Workers and the main thread both write to it.
        self._transcript = threading.RLock()
        self._ids = itertools.count(1)
        self._last = 0  # the id of the last block
        self._stream: tuple[str, int] | None = None  # the text or reasoning being streamed: (kind, block id)
        self._streaming: list[str] = []  # ... and what has arrived of it
        self._width = 0  # the columns of a text block; 0 until the interface says
        self._texts: dict[int, _DrawnText] = {}  # block id -> a finished text with fences or alerts
        self._output: tuple[bool, int] | None = None  # the block printed text goes to: (is stderr, block id)
        self._drafts: dict[str, view.ToolDraft] = {}  # tool call id -> the call the model is still writing
        self._calls: dict[str, dict] = {}  # tool call id -> the block of the calls running
        self._message_blocks: dict[int, int] = {}  # message index -> the block that shows its text
        self._tool_blocks: dict[str, int] = {}  # tool call id -> its block
        self._marks: dict[int, str] = {}  # message index -> label
        status = host.status()
        self._shown = (status.session_id, status.truncations)

    # --- running ---------------------------------------------------------------

    def run(self) -> None:
        """Serve the interface until the user quits or it goes away."""
        self.main_thread = threading.get_ident()
        self.host.attach(self)
        self.host.register_command(
            "theme",
            self._theme_command,
            "pick the colour theme, or switch: /theme <name>",
            complete=lambda args, ctx: [n for n in self.themes()[0] if n.startswith(args)],
        )
        threading.Thread(target=self._complete_loop, name="minimal-complete", daemon=True).start()
        threading.Thread(target=self._action_loop, name="minimal-action", daemon=True).start()
        with self._printing_to_transcript():
            try:
                while not self.quitting and (item := self.channel.next()) is not None:
                    self._take(item)
            finally:
                self.running, self.over = False, True
                self._stop()

    def _take(self, item: dict | Callable[[], Any]) -> None:
        if callable(item):
            item()
        else:
            getattr(self, f"_on_{item['type'].replace('.', '_')}")(item)

    def _stop(self) -> None:
        self.host.stop_git()
        for answered, _ in list(self._dialogs.values()):  # release the workers waiting for an answer
            answered.set()
        if self._worker is not None and self._worker.is_alive():
            self.host.interrupt()
            self._worker.join(QUIT_TIMEOUT)
        self.painter.stop()
        if self._scratch is not None:
            shutil.rmtree(self._scratch, ignore_errors=True)

    @contextmanager
    def _printing_to_transcript(self) -> Iterator[None]:
        before = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = _Printed(self, False), _Printed(self, True)
        try:
            yield
        finally:
            sys.stdout, sys.stderr = before

    def _setting(self, key: str, default: Any) -> Any:
        """The value of the ``ui.<key>`` setting, or ``default`` when no layer sets it."""
        value = self.host.settings.scalar(f"ui.{key}")[0]
        return default if value is None else value

    # --- what the interface sends ----------------------------------------------

    def _on_ready(self, message: dict) -> None:
        if message["version"] != protocol.VERSION:
            raise RuntimeError(
                f"this minimal speaks version {protocol.VERSION} of the interface protocol and the interface version "
                f"{message['version']}: update mnml-agent and mnml-agent-ui together"
            )
        self.running = True
        self._send_theme()
        self._send_history()
        self._replay()
        self.painter.call(self._rebuild)
        for problem in self.host.extension_errors:
            self._put_text("error", f"[extension] could not load {problem}")
        for problem in self.host.extension_problems:
            self._put_text("warning", f"[extension] {problem}")
        if notice := self.host.untrusted_notice():
            self._put_text("warning", notice)
        self.host.warm_up()
        self._start(self.host.begin, turn=False)

    def _on_submit(self, message: dict) -> None:
        text = message["text"].strip()
        if not text:
            return
        self._draft = ""
        if self._submit(text):
            self._remember(text)
        else:
            self.channel.send({"type": "draft", "text": message["text"], "how": "replace"})

    def _on_draft_changed(self, message: dict) -> None:
        self._draft = message["text"]

    def _on_complete(self, message: dict) -> None:
        self._completion_wanted = message["id"]
        self._completions.put(message)

    def _on_key(self, message: dict) -> None:
        name = message["id"]
        if name == "interrupt":
            if self.in_turn and not self.host.interrupting:
                self.host.interrupt()
                self._send_activity()
        elif self.busy:
            return
        elif name == "palette":
            threading.Thread(target=self._palette, name="minimal-palette", daemon=True).start()
        elif name == "cycle_mode":
            if self.host.modes():
                self._start(lambda: self.notify(f"Mode: {self.host.cycle_mode() or 'none'}", "info"), turn=False)
        elif name in self._keys:
            self._run_key(self._keys[name])

    def _palette(self) -> None:
        """Pick a command to run, or to go on writing when it says it takes arguments: ``/name <...>``."""
        commands = self.host.commands()
        name = self.pick("Commands", [(name, f"/{name}", command.description) for name, command in commands.items()])
        if name is None:
            return
        if f"/{name} <" in commands[name].description:
            self.channel.send({"type": "draft", "text": f"/{name} ", "how": "replace"})
        else:
            self.channel.post(lambda: self._submit(f"/{name}"))

    def _on_problem(self, message: dict) -> None:
        self._report(message["text"], f"[extension] {message['text']}")

    def _on_width(self, message: dict) -> None:
        self._width = message["columns"]
        self.painter.post(self._draw_texts)

    def _on_action(self, message: dict) -> None:
        panel = self._panels.get(message["panel"]) or self._views.get(message["panel"])
        run = panel.actions.get(message["action"]) if panel is not None else None
        if run is not None:  # else it was redrawn without it meanwhile
            self._actions.put((message["panel"], partial(run, self.host.ctx, *([] if message["value"] is None else [message["value"]]))))

    def _action_loop(self) -> None:
        """Run what buttons call, one at a time; a turn may be running."""
        while True:
            name, run = self._actions.get()
            try:
                run()
            except Exception as e:
                self._put_text("error", f"[extension] panel {name}: {e}")
            self.invalidate()

    def _on_dialog_answer(self, message: dict) -> None:
        if (dialog := self._dialogs.get(message["id"])) is not None and not dialog[0].is_set():
            dialog[1].append(message["value"])
            dialog[0].set()

    def _on_dialog_highlight(self, message: dict) -> None:
        number, value = message["id"], message["value"]

        def follow() -> None:
            preview, on_highlight = self._previews.get(number, (None, None))
            if on_highlight is not None:
                try:
                    on_highlight(value)
                except Exception as e:
                    self._report(f"dialog {number}", f"on_highlight: {e}")
            if preview is not None:
                try:
                    text = str(preview(value))
                except Exception as e:
                    text = f"(no preview: {e})"
                self.channel.send({"type": "dialog.preview", "id": number, "value": value, "text": text})

        self.painter.post(follow)

    def _on_paste(self, message: dict) -> None:
        threading.Thread(target=self._paste, args=(message["text"],), name="minimal-paste", daemon=True).start()

    def _paste(self, text: str | None) -> None:
        picture = clipboard_picture() if text is None else dropped_picture(text)
        insert = text or ""
        if picture is not None:
            try:
                insert = f"{self.host.add_picture(picture)} "
            except ValueError as e:
                self.notify(f"Picture not attached: {e}", "warning")
        if insert:
            self.channel.send({"type": "draft", "text": insert, "how": "insert"})
        elif text is None and picture is None:
            self.notify("There is no picture in the clipboard: paste text with your terminal's own key", "info")

    def _on_focus(self, message: dict) -> None:
        self.focused = message["focused"]

    def _on_suspended(self, message: dict) -> None:
        """Too late to matter: :meth:`_in_terminal` takes the one it waits for."""

    def _on_quit(self, message: dict) -> None:
        self._quit()

    def _quit(self) -> None:
        self.quitting = self.over = True
        self.channel.send({"type": "exit"})

    # --- turns, commands and keys -----------------------------------------------

    def _submit(self, line: str) -> bool:
        """Send ``line``, a message or a ``/command``. While something runs a message is queued and a command refused;
        returns whether it was taken. Main thread only."""
        if self.busy:
            if line.startswith("/"):
                self.notify("A turn is running: commands wait until it ends (esc interrupts).", "warning")
                return False
            self.host.queue_message(line)
            self._send_activity()
            return True
        if line.startswith("/"):
            command = self.host.command(line[1:].partition(" ")[0])
            if command is not None and command.terminal:
                self._begin_action(turn=False)
                self._in_terminal(lambda: self.host.run_command(line))
                self._end_action()
            else:
                self._start(lambda: self.host.run_command(line), turn=False)
            return True
        message = self.host.expand(line)
        self._forget_dropped()
        self._message_blocks[len(self.host.messages)] = self._put_user(line, message, steered=False)  # appended next
        self._start(lambda: self.host.submit(message), turn=True)
        return True

    def _forget_dropped(self) -> None:
        """Forget the blocks of messages a failed turn or request took back: the next ones have their indexes."""
        kept = len(self.host.messages)
        self._message_blocks = {index: block for index, block in self._message_blocks.items() if index < kept}

    def _run_key(self, spec: KeybindingSpec) -> None:
        def run() -> None:
            try:
                result = spec.run(self.host.ctx)
                if spec.terminal and isinstance(result, str) and result.strip():
                    self.host.ctx.show(result)
            except ExitRepl:
                raise
            except Exception as e:
                self._put_text("error", f"[extension] key {spec.key} ({spec.id}): {e}")

        if spec.terminal:
            self._begin_action(turn=False)
            self._in_terminal(run)
            self._end_action()
        else:
            self._start(run, turn=False)

    def _begin_action(self, turn: bool) -> None:
        self.busy, self.in_turn = True, turn
        self.busy_since = time.monotonic()
        self.progress_text = None
        self._send_activity()
        self._live({"kind": "start", "turn": turn})

    def _start(self, work: Callable[[], Any], turn: bool) -> None:
        """Run ``work`` on a worker thread; :meth:`_end_action` follows on the main one."""

        def run() -> None:
            try:
                work()
            except ExitRepl:
                self.channel.post(self._quit)
                return
            except Exception as e:  # turns and commands report their own; this is minimal's or session_start's
                self._put_text("error", f"{type(e).__name__}: {e}")
            self.channel.post(self._end_action)

        self._begin_action(turn)
        self._worker = threading.Thread(target=run, name="minimal-agent", daemon=True)
        self._worker.start()

    def _end_action(self) -> None:
        """After a turn, command or key: follow a session switch, redraw, notify and send what was queued."""
        status = self.host.status()
        if (status.session_id, status.truncations) != self._shown:
            if status.session_id != self._shown[0]:
                self._marks.clear()  # marks are message indexes of the other session
            self._shown = (status.session_id, status.truncations)
            self._replay()
        with self._transcript:
            self._close_stream()
        was_turn, self.busy, self.in_turn = self.in_turn, False, False
        self.host.refresh_git()
        self._live({"kind": "end"})
        if was_turn:
            self._notify_turn_end()
        self._submit_queued()

    def _submit_queued(self) -> None:
        if not self.busy and not self.quitting and (queued := self.host.next_queued()) is not None:
            self._submit(queued)
        self._send_activity()

    def _in_terminal(self, fn: Callable[[], Any]) -> None:
        """Call ``fn`` on this, the main, thread with the real terminal: the interface lets go of it meanwhile."""
        self.channel.send({"type": "suspend"})
        while (item := self.channel.next()) is not None:
            if isinstance(item, dict) and item["type"] == "suspended":
                break
            self._take(item)
        printed = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
        self.suspended = True
        try:
            fn()
        except ExitRepl:
            self._quit()
        except KeyboardInterrupt:  # Ctrl+C was for the command that had the terminal
            self.notify("Interrupted", "warning")
        finally:
            self.suspended = False
            sys.stdout, sys.stderr = printed
            self.channel.send({"type": "resume"})

    def _remember(self, text: str) -> None:
        """Keep ``text`` in the project's prompt history."""
        self.prompts.size = self._setting("history_size", DEFAULT_SIZE)
        try:
            self.prompts.add(text)
        except OSError as e:
            if not self._history_failed:
                self._history_failed = True
                self.notify(f"Could not save the prompt history: {e}", "warning")
        self._send_history()

    def _notify_turn_end(self) -> None:
        """Ring or notify (``ui.notify``) if the turn that ended was long and the terminal is in the background. One that
        never reports its focus counts as in the background."""
        mode, elapsed = self._setting("notify", "off"), time.monotonic() - self.busy_since
        if mode != "off" and elapsed >= self._setting("notify_after", DEFAULT_AFTER):
            if not self.focused and not self.host.queued_messages():
                self.terminal_write(sequence(mode, elapsed))

    def _complete_loop(self) -> None:
        """Answer the completion requests, skipping the ones a later keystroke replaced."""
        while True:
            asked = self._completions.get()
            if asked["id"] != self._completion_wanted:
                continue
            found = completion.complete(
                self.host,
                asked["text"],
                asked["cursor"],
                lambda name, e: self._report(f"complete:{name}", f"[extension] /{name} completion: {e}"),
            )
            self.channel.send({"type": "completions", "id": asked["id"], **vars(found)})

    # --- state the interface shows ----------------------------------------------

    def _send_activity(self) -> None:
        self.channel.send(
            {
                "type": "activity",
                "busy": self.busy,
                "turn": self.in_turn,
                "interrupting": self.in_turn and self.host.interrupting,
                "elapsed": time.monotonic() - self.busy_since if self.busy else 0.0,
                "progress": self.progress_text,
                "queued": self.host.queued_messages(),
            }
        )

    def _send_history(self) -> None:
        self.channel.send({"type": "history", "entries": self.prompts.entries})

    def _send_theme(self) -> None:
        spec = self.host.themes.get(self.theme, palette.BUILTIN)
        self._colors = {"name": self.theme, "dark": spec.dark, "colors": palette.complete(spec.dark, spec.colors)}
        self.channel.send({"type": "theme", **self._colors})

    def _rebuild(self) -> None:
        """Send the header, the layout and the panels again: at the start and after a reload. Painter thread."""
        host, settings = self.host, self.host.settings
        self._reported.clear()
        layout = host.layout()
        bound, key_problems = host.key_map()
        self._keys = {b.id: b.spec for b in bound if b.spec is not None}
        self._panels = {}
        areas: dict[str, list[protocol.Placement]] = {}
        for area in config.UI_AREAS:
            placed = [p for p in layout.in_area(area) if p.kind == "panel"]
            self._panels.update({p.name: _PanelView(p.spec) for p in placed})
            areas[area] = [
                {
                    "name": p.name,
                    "title": p.title or "",
                    "collapsible": p.collapsible,
                    "collapsed": p.collapsed,
                    "height": p.height,
                }
                for p in placed
            ]
        self.channel.send({"type": "interfaces", "modules": self._interfaces()})
        logo = host.logo
        self.channel.send(
            {
                "type": "header",
                "version": __version__,
                "logo": view.logo_cells(logo) if logo is not None else None,
                "align": logo.align if logo is not None else "left",
            }
        )
        self.channel.send(
            {
                "type": "layout",
                "areas": areas,
                "sidebar": settings.ui_sidebar,
                "sidebar_width": settings.ui_sidebar_width,
                "compact": settings.ui_density == "compact",
                "prompt_glyph": settings.ui_prompt_glyph or glyphs.PROMPT,
                "placeholder": settings.ui_placeholder or PLACEHOLDER,
                "composer_lines": self._setting("composer_max_lines", COMPOSER_LINES),
                "preview_lines": self._setting("preview_lines", PREVIEW_LINES),
                "keys": [{"key": b.key, "id": b.id, "idle": b.id != "interrupt"} for b in bound if b.key is not None],
            }
        )
        self._set_timers()
        for problem in (*layout.problems, *key_problems):
            self._put_text("error", f"[ui] {problem}")
        self._tell({"kind": "end"})  # panels start from nothing running, and it draws them
        self._draw_texts()  # a reload may have brought other renderers

    def _set_timers(self) -> None:
        self.painter.every(
            {
                panel.spec.name: (panel.spec.interval, partial(self._draw_panel, panel))
                for panel in self._shown_panels()
                if panel.spec.interval
            }
        )

    def _interfaces(self) -> list[protocol.Module]:
        """Write the reviewed copy of every ``ui.tsx`` where the interface can load it. What it runs never comes from the
        extension's own folder, where it may have changed since; and a changed one has another path, so it is loaded anew."""
        modules: list[protocol.Module] = []
        for ext_id, files in self.host.interfaces.items():
            if self._scratch is None:
                self._scratch = tempfile.mkdtemp(prefix="minimal-ui-")
            digest = hashlib.sha256(ext_id.encode())
            for name, data in files.items():
                digest.update(b"\0" + name.encode() + b"\0" + data)
            folder = Path(self._scratch, digest.hexdigest()[:16])
            if not folder.exists():
                for name, data in files.items():
                    path = folder / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            modules.append({"id": ext_id, "path": str(folder / INTERFACE)})
        return modules

    # --- extensions' drawing code (painter thread) --------------------------------

    def _report(self, key: str, text: str) -> None:
        """Show ``text`` as an error, once per ``key`` until the next reload."""
        if key not in self._reported:
            self._reported.add(key)
            self._put_text("error", text)

    def _live(self, event: dict) -> None:
        """Tell the panels what happens during a turn, then redraw."""
        self.painter.post(partial(self._tell, event))

    def _tell(self, event: dict) -> None:
        for panel in self._shown_panels():
            if panel.spec.live is not None and not panel.failed:
                try:
                    panel.spec.live(self.host.ctx, event)
                except Exception as e:
                    self._fail(panel, e)
        self._redraw()

    def _shown_panels(self) -> list[_PanelView]:
        return [*self._panels.values(), *self._views.values()]

    def _redraw(self) -> None:
        for panel in self._shown_panels():
            self._draw_panel(panel)
        self._draw_status()

    def _draw_panel(self, panel: _PanelView) -> None:
        if panel.failed:
            return
        try:
            component = component_of(panel.spec.render(self.host.ctx))
            actions: dict[str, Click] = {}
            drawn = view.node(component, actions) if component is not None else None
        except Exception as e:
            self._fail(panel, e)
            return
        panel.actions = actions
        if drawn != panel.sent:
            panel.sent = drawn
            self.channel.send({"type": "panel", "name": panel.spec.name, "content": drawn})

    def _fail(self, panel: _PanelView, error: Exception) -> None:
        panel.failed = True
        self.channel.send({"type": "panel", "name": panel.spec.name, "content": None})
        self._report(f"panel:{panel.spec.name}", f"[extension] panel {panel.spec.name}: {error}")

    def _draw_status(self) -> None:
        status, layout = self.host.status(), self.host.layout()
        sides: dict[str, list[StyledLine]] = {}
        for side in ("left", "right"):
            pieces = [(p.order, p.seq, line) for p in layout.segments(side) if (line := self._segment(p, status))]
            if side == "right" and status.untrusted:  # not a segment of its own: it must not be hidden
                pieces.append((99, -2, [(f"{glyphs.WARNING} {status.untrusted} untrusted", "warning")]))
            sides[side] = [line for _, _, line in sorted(pieces, key=lambda p: p[:2])]
        self.channel.send({"type": "status", "left": view.wire_lines(sides["left"]), "right": view.wire_lines(sides["right"])})

    def _segment(self, placed: Placed, status: HostStatus) -> StyledLine | None:
        """What one status segment shows now; one that fails is skipped and reported once."""
        if placed.spec is None:
            return self._builtin_segment(placed.name, status)
        try:
            value = placed.spec.render(self.host.ctx)
            return None if value is None else styled_line(value)
        except Exception as e:
            self._report(f"status:{placed.name}", f"[extension] status {placed.name}: {e}")
            return None

    def _builtin_segment(self, name: str, status: HostStatus) -> StyledLine | None:
        if name == "model":
            return [(f"{glyphs.MODEL} {status.model}", "$model"), (f"{glyphs.DOT}{status.provider}", "muted")]
        if name == "path":
            return [(_short_path(status.cwd), "$path")]
        if name == "git":
            if (git := self.host.ctx.git()) is None:
                return None
            text = f"{glyphs.BRANCH} {git.branch or 'detached'}{' *' if git.dirty else ''}"
            return [(text, "$git_dirty" if git.dirty else "$git_clean")]
        if name == "mode":
            return [(f"mode {status.mode}", "accent")] if status.mode else None
        if name == "context":
            tokens = status.context_tokens
            return [(f"{tokens / 1000:.1f}k ctx", "dim")] if tokens is not None else None
        if name == "extensions":
            return [(f"{status.extensions} ext", "dim")]
        return [(f"session {status.session_id}", "dim")]

    def _tool_block(self, call: dict, result: dict | None, cwd: str) -> dict:
        """The block of ``call``, less its id: running while ``result`` is ``None``."""
        body: Any = self._rendered(call, result)
        quiet = body is None and call["name"] in LOOKS and not (result and result["is_error"])
        if body is None:
            body = view.call_body(call, cwd) if result is None else view.result_body(call, result)
        state = "running" if result is None else "error" if result["is_error"] else "ok"
        block = {"kind": "tool", "name": call["name"], "title": view.tool_title(call), "state": state, "body": body}
        return {**block, "quiet": True} if quiet else block

    def _rendered(self, call: dict, result: dict | None) -> protocol.LinesBody | protocol.DrawnBody | None:
        """What an extension's ``tool:<name>`` renderer draws for ``call``; ``None`` for the default drawing."""
        kind = f"tool:{call['name']}"
        if kind not in self.host.renderers:
            return None
        drawn = self.painter.call(lambda: self._render_block({"kind": kind, "call": call, "result": result}))
        if drawn is None:
            return None
        return view.lines_body(drawn) if isinstance(drawn, list) else {"kind": "drawn", "node": drawn}

    # --- transcript ---------------------------------------------------------------

    def _put(self, block: dict) -> int:
        with self._transcript:
            if "id" not in block:
                block["id"] = self._last = next(self._ids)
            self.channel.send({"type": "block.put", "block": block})
            return block["id"]

    def _put_text(self, kind: str, text: str) -> int:
        """A block of plain text: ``output``, ``warning`` or ``error``."""
        with self._transcript:
            self._close_stream()
            return self._put({"kind": kind, "text": text.rstrip("\n")})

    def _put_user(self, text: str, message: Expansion, steered: bool) -> int:
        with self._transcript:
            self._close_stream()
            return self._put({"kind": "user", "text": text, "notes": message.notes(), "steered": steered})

    def _close_stream(self) -> None:
        """End the text or reasoning being streamed: what comes next goes in a new block."""
        if self._stream is not None:
            kind, number = self._stream
            self.channel.send({"type": "block.done", "id": number})
            self._stream = None
            if kind == "text":
                self._text_done(number, "".join(self._streaming))

    def _text_done(self, number: int, source: str) -> None:
        """Have the extensions' renderers draw their parts of the finished text block ``number``, if it has any."""
        text = _DrawnText(source)
        if any(block is not None for _, block in text.pieces):
            self._texts[number] = text
            self.painter.post(partial(self._draw_text, number))

    def _draw_texts(self) -> None:
        for number in list(self._texts):
            self._draw_text(number)

    def _draw_text(self, number: int) -> None:
        """Draw the parts of a text block extensions have renderers for. On the painter thread."""
        text = self._texts.get(number)
        if text is None or not self._width:
            return
        parts: list[str | list[protocol.Styled] | protocol.Node] = []
        for source, block in text.pieces:
            own = self._render_block({**block, "width": self._width}) if block is not None else None
            if own is not None:
                parts.append(own)
            elif parts and isinstance(before := parts[-1], str):
                parts[-1] = f"{before}\n{source}"
            else:
                parts.append(source)
        drawn = parts if any(not isinstance(part, str) for part in parts) else None
        if drawn != text.sent:
            text.sent = drawn
            self.channel.send({"type": "block.parts", "id": number, "parts": drawn})

    def _render_block(self, block: dict) -> list[protocol.Styled] | protocol.Node | None:
        """What the extension's renderer of ``block["kind"]`` draws: lines or a component; ``None`` for the default drawing."""
        kind = block["kind"]
        spec = self.host.renderers.get(kind)
        if spec is None:
            return None
        try:
            component = component_of(spec.render(self.host.ctx, block))
            if component is None:
                return None
            actions: dict[str, Click] = {}
            node = view.node(component, actions)
            if actions:
                raise ValueError(f"{', '.join(actions)}: only a panel or a view can have something to click")
            return node["lines"] if node["kind"] == "lines" else node
        except Exception as e:
            self._report(f"renderer:{kind}", f"[extension] renderer {kind}: {e}")
            return None

    def _streamed(self, kind: str, chunk: str) -> None:
        with self._transcript:
            if self._stream is not None and self._stream[0] == kind:
                self._streaming.append(chunk)
                self.channel.send({"type": "block.append", "id": self._stream[1], "text": chunk})
                return
            self._close_stream()
            number = self._put({"kind": kind, "text": chunk, "done": False})
            self._stream = (kind, number)
            self._streaming = [chunk]
            if kind == "text":
                self._message_blocks.setdefault(len(self.host.messages), number)  # appended when the reply ends

    def printed(self, text: str, stderr: bool) -> None:
        """Text printed by a command or an extension: consecutive pieces share a block."""
        with self._transcript:
            if self._output is not None and self._output == (stderr, self._last):
                self.channel.send({"type": "block.append", "id": self._last, "text": text})
                return
            self._close_stream()
            self._output = (stderr, self._put({"kind": "error" if stderr else "output", "text": text}))

    def _replay(self) -> None:
        """Send the whole transcript of the current session: its last :data:`REPLAY_LIMIT` messages."""
        messages, cwd = self.host.messages, self.host.status().cwd
        hidden = max(0, len(messages) - REPLAY_LIMIT)
        blocks: list[dict] = []
        calls: dict[str, tuple[dict, dict]] = {}  # tool call id -> (the call, its block)

        def add(block: dict) -> dict:
            block["id"] = self._last = next(self._ids)
            blocks.append(block)
            return block

        def add_user(index: int, text: str) -> None:
            body, attached = split_attachments(text)
            notes = [f"attached {', '.join(attached)}"] if attached else []
            block = add({"kind": "user", "text": body, "notes": notes, "steered": False})
            self._message_blocks.setdefault(index, block["id"])

        with self._transcript:
            self._stream = self._output = None
            self._texts.clear()
            self._drafts.clear()
            self._message_blocks.clear()
            self._tool_blocks.clear()
            self._marks = {i: label for i, label in self._marks.items() if i < len(messages)}
            if hidden:
                add({"kind": "output", "text": f"… {hidden} earlier messages not shown"})
            for index, message in enumerate(messages[hidden:], hidden):
                content, user = message["content"], message["role"] == "user"
                if isinstance(content, str):
                    add_user(index, content)
                    continue
                for part in content:
                    kind = part.get("type")
                    if kind == "text" and user:
                        add_user(index, part["text"])
                    elif kind == "text":
                        self._message_blocks.setdefault(index, add({"kind": "text", "text": part["text"], "done": True})["id"])
                    elif kind == "image" and user and blocks and blocks[-1]["kind"] == "user":
                        blocks[-1]["notes"].append(f"attached {image_summary(part)}")
                    elif kind == "thinking" and part.get("thinking", "").strip():
                        add({"kind": "thinking", "text": part["thinking"], "done": True})
                    elif kind == "tool_use":
                        block = add(self._tool_block(part, None, cwd))
                        calls[part["id"]] = (part, block)
                        self._tool_blocks[part["id"]] = block["id"]
                    elif kind == "tool_result" and part["tool_use_id"] in calls:
                        call, block = calls[part["tool_use_id"]]
                        done = self._tool_block(call, {"is_error": False, **part}, cwd)
                        block.update(done, body=done["body"] or block["body"])
            self.channel.send({"type": "transcript.reset", "blocks": blocks})
            for block in blocks:
                if block["kind"] == "text":
                    self._text_done(block["id"], block["text"])
            self._send_marks()

    def _block_of(self, index: int) -> int | None:
        """The block that shows ``ctx.messages[index]``: that of its text, else that of its first tool call."""
        if (number := self._message_blocks.get(index)) is not None:
            return number
        messages = self.host.messages
        if not 0 <= index < len(messages) or isinstance(messages[index]["content"], str):
            return None
        ids = (b.get("id") if b.get("type") == "tool_use" else b.get("tool_use_id") for b in messages[index]["content"])
        return next((self._tool_blocks[i] for i in ids if i in self._tool_blocks), None)

    def _send_marks(self) -> None:
        marks: dict[int, str] = {}  # a call and its result share a block: one of their labels is on it
        for index, label in sorted(self._marks.items()):
            if (number := self._block_of(index)) is not None:
                marks[number] = label or marks.get(number, "")
        self.channel.send({"type": "marks", "marks": list(marks.items())})

    # --- Frontend: a turn -----------------------------------------------------------

    def text(self, chunk: str) -> None:
        self._streamed("text", chunk)

    def thinking(self, chunk: str) -> None:
        self._streamed("thinking", chunk)

    def request_start(self) -> None:
        with self._transcript:
            self._close_stream()
            self._forget_dropped()
            for draft in self._drafts.values():
                self.channel.send({"type": "block.drop", "id": draft.id})
            self._drafts.clear()

    def tool_input(self, call_id: str, name: str, chunk: str) -> None:
        with self._transcript:
            draft = self._drafts.get(call_id)
            if draft is None:
                self._close_stream()
                self._last = next(self._ids)
                draft = self._drafts[call_id] = view.ToolDraft(self._last, name)
            draft.feed(chunk)
            block = {"kind": "tool", "id": draft.id, "name": name, "title": draft.title(), "state": "writing", "body": None}
            self._put(block)

    def steered(self, message: Expansion) -> None:
        self._put_user(split_attachments(message.text)[0], message, steered=True)
        self._send_activity()

    def tool_call(self, call: dict) -> None:
        block = self._tool_block(call, None, self.host.status().cwd)
        with self._transcript:
            self._close_stream()
            if (draft := self._drafts.pop(call["id"], None)) is not None:
                block["id"] = draft.id
            self._tool_blocks[call["id"]] = self._put(block)
            self._calls[call["id"]] = block
        self._live({"kind": "tool_call", "call": call})

    def tool_result(self, call: dict, result: dict) -> None:
        block = self._tool_block(call, result, self.host.status().cwd)
        with self._transcript:
            if (running := self._calls.pop(call["id"], None)) is not None:
                self._put({**block, "id": running["id"], "body": block["body"] or running["body"]})
        self._live({"kind": "tool_result", "call": call, "result": result})

    def turn_end(self, error: str | None) -> None:
        self.request_start()  # a call that was being written will not run
        with self._transcript:
            for block in self._calls.values():  # interrupted: no result of theirs will come
                self._put({**block, "state": "error"})
            self._calls.clear()
        if error:
            self._put_text("error", f"Error: {error}")

    # --- Frontend: questions ----------------------------------------------------------

    def _plain(self) -> ConsoleFrontend | None:
        """Who asks while a command has the terminal; ``None`` while the interface does."""
        if self.over:
            return None
        on_main = threading.get_ident() == self.main_thread
        return ConsoleFrontend() if self.suspended or on_main or not self.running else None

    def _dialog(self, kind: str, title: str, timeout: float | None, **fields: Any) -> Any:
        """Open a dialog and wait for its answer: ``None`` if it is cancelled, ``timeout`` seconds pass or the user quits."""
        if self.over:
            return None
        number = next(self._ids)
        answered, answer = threading.Event(), list[Any]()
        self._dialogs[number] = (answered, answer)
        self._previews[number] = (fields.pop("preview", None), fields.pop("on_highlight", None))
        try:
            self.channel.send({"type": "dialog.open", "id": number, "kind": kind, "title": title, **fields})
            mode = self._setting("notify", "off")
            if self.in_turn and not self.focused and mode != "off":  # the agent is blocked until the user answers
                self.terminal_write(waiting_sequence(mode))
            if not answered.wait(timeout):
                answered.set()  # an answer that comes now is too late
                self.channel.send({"type": "dialog.close", "id": number})
            return answer[0] if answer else None
        finally:
            del self._dialogs[number], self._previews[number]

    def ask(self, question: str, timeout: float | None = None) -> bool:
        if (console := self._plain()) is not None:
            return console.ask(question, timeout)
        return self._dialog("ask", question, timeout) is True

    def permission(self, question: str, rule: str | None, saved_in: str | None) -> str:
        if (console := self._plain()) is not None:
            return console.permission(question, rule, saved_in)
        return self._dialog("permission", question, None, rule=rule, saved_in=saved_in) or "deny"

    def choose(self, title: str, options: list[tuple[str, str]], timeout: float | None = None) -> str | None:
        if (console := self._plain()) is not None:
            return console.choose(title, options, timeout)
        return self._dialog("choose", title, timeout, options=[{"value": v, "label": label} for v, label in options])

    def choose_many(
        self, title: str, options: list[tuple[str, str, bool]], timeout: float | None = None
    ) -> list[str] | None:
        if (console := self._plain()) is not None:
            return console.choose_many(title, options, timeout)
        rows = [{"value": value, "label": label, "checked": checked} for value, label, checked in options]
        ticked = self._dialog("choose_many", title, timeout, options=rows)
        return None if ticked is None else [value for value, _, _ in options if value in ticked]

    def browse(self, title: str, options: list[tuple[str, str, str, bool]], preview: Callable[[str], str]) -> list[str] | None:
        """Tick any of ``(value, label, detail, checked)`` in a list with a filter, ``preview(value)`` of the highlighted one
        beside it; the ticked values, or ``None`` if cancelled. ``/ext`` uses it."""
        rows = [{"value": v, "label": label, "detail": detail, "checked": on} for v, label, detail, on in options]
        return self._dialog("choose_many", title, None, options=rows, filter=True, follow=True, preview=preview)

    def ask_text(self, title: str, timeout: float | None = None) -> str | None:
        if (console := self._plain()) is not None:
            return console.ask_text(title, timeout)
        return (self._dialog("text", title, timeout) or "").strip() or None

    def pick(
        self,
        title: str,
        items: list[tuple[str, str, str]],
        *,
        preview: Callable[[str], str] | None = None,
        on_highlight: Callable[[str], Any] | None = None,
        filter: bool = True,
        timeout: float | None = None,
    ) -> str | None:
        if (console := self._plain()) is not None:
            return console.pick(title, items, preview=preview, on_highlight=on_highlight, filter=filter, timeout=timeout)
        rows = [{"value": value, "label": label, "detail": detail} for value, label, detail in items]
        follow = preview is not None or on_highlight is not None
        return self._dialog(
            "pick", title, timeout, options=rows, filter=filter, follow=follow, preview=preview, on_highlight=on_highlight
        )

    def overlay(self, content: Any, title: str = "", timeout: float | None = None) -> None:
        if (console := self._plain()) is not None:
            console.overlay(content, title, timeout)
            return
        self._dialog("overlay", title, timeout, lines=view.wire_lines(styled_lines(content) or []))

    def view(self, render: Callable[[Any], Any], title: str = "", interval: float = 0.0) -> Any:
        if (console := self._plain()) is not None:
            return console.view(render, title, interval)
        panel = _PanelView(PanelSpec(f"view {next(self._ids)}", render, interval=interval))
        name = panel.spec.name
        self._views[name] = panel
        try:
            self.painter.call(partial(self._draw_panel, panel))
            if panel.failed:
                return None
            self.painter.post(self._set_timers)
            return self._dialog("view", title, None, panel=name)
        finally:
            del self._views[name]
            self.channel.send({"type": "panel", "name": name, "content": None})
            self.painter.post(self._set_timers)

    # --- Frontend: the rest --------------------------------------------------------------

    def themes(self) -> tuple[list[str], str]:
        """The colour themes on offer, the built-in one first, and the current one."""
        names = [palette.DEFAULT, *(name for name in self.host.themes if name != palette.DEFAULT)]
        return names, getattr(self, "theme", palette.DEFAULT)

    def theme_name(self) -> str | None:
        return self.theme

    def set_theme(self, name: str) -> bool:
        if name not in self.themes()[0]:
            return False
        if name != self.theme:
            self.theme = name
            self._send_theme()
            self.painter.post(self._theme_changed)
        return True

    def _theme_changed(self) -> None:
        self.host.theme_changed()
        self._redraw()

    def _theme_command(self, args: str, ctx: Any) -> None:
        """``/theme [name]``: pick a colour theme in a list with samples, or switch to ``name``."""
        names, current = self.themes()
        if not args and len(names) == 1:
            print(f"Only the built-in {names[0]} theme is installed; get more from /ext → Themes.")
            return
        name: str | None = args
        if not args:
            options = []
            for n in names:
                spec = self.host.themes.get(n, palette.BUILTIN)
                colors = palette.complete(spec.dark, spec.colors)
                swatch = [colors[c] for c in ("background", "foreground", "accent", "secondary", "success", "warning", "error")]
                options.append({"value": n, "label": f"{n} (current)" if n == current else n, "swatch": swatch})
            name = self._dialog("choose", "Theme · more in /ext → Themes", None, options=options)
        if name is None:
            return
        if not self.set_theme(name):
            raise ValueError(f"no theme {name!r}; installed: {', '.join(names)} (more in /ext → Themes)")
        print(f"Theme: {name}")

    def reloaded(self) -> None:
        if not self.running:
            return
        if self.theme not in self.themes()[0]:
            self.theme = palette.DEFAULT
        before = self._colors
        self._send_theme()  # an edited theme may keep its name
        self.painter.call(self._rebuild)
        if before != self._colors:
            self.painter.post(self.host.theme_changed)

    def notify(self, text: str, kind: str) -> None:
        self.channel.send({"type": "notice", "text": text, "kind": kind})

    def show(self, text: str, kind: str) -> None:
        self._put_text("error" if kind == "error" else "output", text)

    def queued(self) -> None:
        self.channel.post(self._submit_queued)

    def progress(self, text: str | None) -> None:
        self.progress_text = text
        if self.busy:
            self._send_activity()

    def mode_changed(self) -> None:
        self.invalidate()

    def invalidate(self) -> None:
        if self._invalidated.is_set():
            return
        self._invalidated.set()

        def redraw() -> None:
            time.sleep(INVALIDATE_DELAY)
            self._invalidated.clear()
            if self.running:
                self._redraw()

        self.painter.post(redraw)

    def draft(self) -> str:
        return self._draft

    def set_draft(self, text: str, append: bool) -> None:
        self._draft = self._draft + text if append else text
        self.channel.send({"type": "draft", "text": text, "how": "append" if append else "replace"})

    def terminal_write(self, data: str) -> bool:
        if not self.running or self.suspended:
            return console_terminal_write(data)
        self.channel.send({"type": "terminal.write", "data": data})
        return True

    def copy_text(self, text: str) -> bool:
        """Put ``text`` on the clipboard through the terminal (OSC 52); ``/copy`` calls it."""
        self.channel.send({"type": "copy", "text": text})
        return True

    def transcript_scroll_to(self, message_index: int) -> bool:
        with self._transcript:
            number = self._block_of(message_index)
        if number is not None:
            self.channel.send({"type": "scroll.to", "id": number})
        return number is not None

    def transcript_mark(self, message_index: int, label: str) -> None:
        with self._transcript:
            self._marks[message_index] = label
            self._send_marks()

    def transcript_unmark(self, message_index: int | None) -> None:
        with self._transcript:
            if message_index is None:
                self._marks.clear()
            else:
                self._marks.pop(message_index, None)
            self._send_marks()

    def transcript_marks(self) -> list[tuple[int, str]]:
        return sorted(self._marks.items())
