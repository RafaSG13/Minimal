"""What extensions do to the interface through ``ctx``: questions, the transcript, the theme, the prompt and redraws."""

from __future__ import annotations

import contextlib
import io
import json
import threading
import unittest
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from unittest import mock

from minimal import config
from minimal.core import session
from minimal.core.app import ConsoleFrontend
from minimal.core.context import UI, Transcript
from minimal.extensions.registry import THEME_COLORS, styled_line
from minimal.ui import bridge

from tests.bridge_base import WAIT, BridgeBase, Interface, call, says, text

ITEMS = [("apple", "Apple", "fruit"), ("banana", "Banana"), ("cherry", "Cherry")]

RESULT = {"type": "tool_result", "tool_use_id": "c1", "content": "contents", "is_error": False}

MESSAGES = [
    {"role": "user", "content": "first question"},
    {
        "role": "assistant",
        "content": [text("Let me look. NEEDLE here"), call("c1", "read", path="notes.txt")],
    },
    {"role": "user", "content": [RESULT]},
    {"role": "assistant", "content": [text("answer one")]},
    {"role": "user", "content": "second question"},
    {"role": "assistant", "content": [text("answer two")]},
]


class CtxBase(BridgeBase):
    """Calls ``ctx`` from worker threads, as tools and commands do."""

    def setUp(self) -> None:
        super().setUp()
        for target, name in ((config, "TRUST_FILE"), (session, "SESSIONS_DIR")):
            patcher = mock.patch.object(target, name, self.root / "home" / name.lower())
            patcher.start()
            self.addCleanup(patcher.stop)
        self.workers = ThreadPoolExecutor()
        self.addCleanup(self.workers.shutdown)

    def later(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future:
        return self.workers.submit(fn, *args, **kwargs)

    def settled(self, ui: Interface) -> None:
        """Wait until everything sent so far has arrived."""
        self.bridge.notify("settled", "info")
        ui.until("notice", text="settled")


class DialogTest(CtxBase):
    def questions(self) -> list[tuple[str, Any, Callable[..., Any], tuple]]:
        """``(kind of dialog, what a cancel returns, method, arguments)`` of every question."""
        ui = self.app.context.ui
        return [
            ("ask", False, ui.ask, ("q",)),
            ("choose", None, ui.choose, ("t", [("a", "A")])),
            ("choose_many", None, ui.choose_many, ("t", [("a", "A", True)])),
            ("text", None, ui.ask_text, ("t",)),
            ("pick", None, ui.pick, ("t", [("a", "A")])),
            ("overlay", None, ui.overlay, ("words", "title")),
        ]

    def test_a_timeout_returns_what_a_cancel_returns_and_closes_the_dialog(self) -> None:
        ui = self.start()
        for kind, cancelled, method, args in self.questions():
            with self.subTest(kind):
                answer = self.later(method, *args)
                ui.send("dialog.answer", id=ui.until("dialog.open", kind=kind)["id"], value=None)
                self.assertIs(cancelled, answer.result(WAIT))
                answer = self.later(method, *args, timeout=0.01)
                ui.until("dialog.close", id=ui.until("dialog.open", kind=kind)["id"])
                self.assertIs(cancelled, answer.result(WAIT))

    def test_an_answer_goes_to_its_own_dialog_and_one_that_is_late_to_none(self) -> None:
        ui = self.start()
        ask = self.app.context.ui
        late = self.later(ask.ask_text, "late", timeout=0.01)
        closed = ui.until("dialog.close")["id"]
        self.assertIsNone(late.result(WAIT))
        below = self.later(ask.ask_text, "below")
        first = ui.until("dialog.open", title="below")["id"]
        above = self.later(ask.choose, "above", [("a", "A"), ("b", "B")], timeout=60)
        second = ui.until("dialog.open", title="above")["id"]
        ui.send("dialog.answer", id=closed, value="too late")
        ui.send("dialog.answer", id=first, value="for below")
        self.assertEqual("for below", below.result(WAIT))
        self.assertFalse(above.done())
        ui.send("dialog.answer", id=second, value="b")
        self.assertEqual("b", above.result(WAIT))
        self.settled(ui)
        self.assertEqual([closed], [m["id"] for m in ui.seen if m["type"] == "dialog.close"])

    def test_quitting_wakes_every_worker_that_waits_for_an_answer(self) -> None:
        ui = self.start()
        first = self.later(self.app.context.ui.ask, "one?")
        ui.until("dialog.open", kind="ask")
        second = self.later(self.app.context.ui.pick, "two", ITEMS, timeout=60)
        ui.until("dialog.open", kind="pick")
        ui.send("quit")
        self.assertIs(False, first.result(WAIT))
        self.assertIsNone(second.result(WAIT))

    def test_a_pick_says_what_the_list_needs_and_follows_the_highlight_only_if_someone_listens(self) -> None:
        ui = self.start()
        pick = self.app.context.ui.pick
        for options, filtered, follow in (
            ({}, True, False),
            ({"filter": False}, False, False),
            ({"preview": str}, True, True),
            ({"on_highlight": str}, True, True),
        ):
            with self.subTest(options):
                picked = self.later(pick, "Fruit", ITEMS, **options)
                dialog = ui.until("dialog.open", kind="pick")
                self.assertEqual((filtered, follow), (dialog["filter"], dialog["follow"]))
                self.assertEqual({"value": "apple", "label": "Apple", "detail": "fruit"}, dialog["options"][0])
                ui.send("dialog.answer", id=dialog["id"], value="cherry")
                self.assertEqual("cherry", picked.result(WAIT))

    def test_failing_highlight_functions_are_reported_and_the_pick_goes_on(self) -> None:
        ui = self.start()
        seen: list[str] = []

        def on_highlight(value: str) -> None:
            seen.append(value)
            raise RuntimeError("cannot follow")

        def preview(value: str) -> str:
            if value == "apple":
                raise RuntimeError("cannot show")
            return f"about {value}"

        picked = self.later(self.app.context.ui.pick, "Fruit", ITEMS, preview=preview, on_highlight=on_highlight)
        number = ui.until("dialog.open", kind="pick")["id"]
        ui.send("dialog.highlight", id=number, value="apple")
        self.assertIn("cannot show", ui.until("dialog.preview", value="apple")["text"])
        ui.send("dialog.highlight", id=number, value="banana")
        self.assertEqual("about banana", ui.until("dialog.preview", value="banana")["text"])
        ui.send("dialog.answer", id=number, value="banana")
        self.assertEqual("banana", picked.result(WAIT))
        self.assertEqual(["apple", "banana"], seen)
        errors = [b["text"] for b in ui.blocks() if b["kind"] == "error"]
        self.assertEqual(1, len(errors), errors)  # not once per row
        self.assertIn("cannot follow", errors[0])

    def test_an_overlay_sends_text_as_it_is_and_styles_as_theme_colours(self) -> None:
        ui = self.start()
        overlay = self.app.context.ui.overlay
        for content, lines in (
            ("see [bold]this[/bold]\n", [[["see [bold]this[/bold]", ""]], [["", ""]]]),
            (
                [[("added ", "$diff-added"), ("name", "bold $accent")], "plain"],
                [[["added ", "diff_added"], ["name", "bold accent"]], [["plain", ""]]],
            ),
        ):
            shown = self.later(overlay, content, "Help")
            dialog = ui.until("dialog.open", kind="overlay")
            self.assertEqual(("Help", lines), (dialog["title"], dialog["lines"]))
            ui.send("dialog.answer", id=dialog["id"], value=None)
            self.assertIsNone(shown.result(WAIT))
        with self.assertRaisesRegex(ValueError, "expected text"):
            self.later(overlay, 42).result(WAIT)


class TranscriptTest(CtxBase):
    def setUp(self) -> None:
        super().setUp()
        (self.cwd / "notes.txt").write_text("contents\n")

    def marked(self, ui: Interface) -> dict[str, str]:
        """The marks as the interface has them: what each marked block shows -> its label."""
        self.settled(ui)
        marks = [m for m in ui.seen if m["type"] == "marks"][-1]["marks"]
        shown = {b["id"]: b["name"] if b["kind"] == "tool" else b["text"] for b in ui.blocks()}
        return {shown[number]: label for number, label in marks}

    def test_marks_are_put_on_the_block_that_shows_each_message(self) -> None:
        ui = self.start(messages=MESSAGES)
        transcript = self.app.context.transcript
        transcript.mark(0, "the question")
        transcript.mark(1, "a")
        transcript.mark(1, "b")
        transcript.mark(2, "the result")
        self.assertEqual(
            {"first question": "the question", "Let me look. NEEDLE here": "b", "read": "the result"}, self.marked(ui)
        )
        self.assertEqual([(0, "the question"), (1, "b"), (2, "the result")], transcript.marks())
        transcript.unmark(1)
        transcript.unmark(1)  # it has none now: nothing happens
        self.assertEqual({"first question", "read"}, set(self.marked(ui)))
        transcript.unmark()
        self.assertEqual(({}, []), (self.marked(ui), transcript.marks()))

    def test_a_call_and_its_result_share_a_block_that_stays_marked_until_both_marks_go(self) -> None:
        asked = {"role": "assistant", "content": [call("c1", "read", path="x")]}
        ui = self.start(messages=[MESSAGES[0], asked, MESSAGES[2]])
        transcript = self.app.context.transcript
        transcript.mark(1)
        transcript.mark(2)
        transcript.unmark(1)
        self.assertEqual({"read"}, set(self.marked(ui)))
        transcript.unmark(2)
        self.assertEqual({}, self.marked(ui))

    def test_messages_that_are_not_drawn_cannot_be_scrolled_to_and_keep_their_marks(self) -> None:
        with mock.patch.object(bridge, "REPLAY_LIMIT", 3):
            ui = self.start(messages=MESSAGES)
        transcript = self.app.context.transcript
        self.assertIn("3 earlier messages", ui.blocks()[0]["text"])
        self.assertFalse(transcript.scroll_to(0))
        transcript.mark(0, "hidden")
        self.assertEqual(({}, [(0, "hidden")]), (self.marked(ui), transcript.marks()))
        self.assertTrue(transcript.scroll_to(5))
        self.assertEqual(ui.blocks()[-1]["id"], ui.until("scroll.to")["id"])

    def test_blocks_of_a_live_turn_belong_to_their_messages_too(self) -> None:
        ui = self.start(lambda on_text: [*says("looking")(on_text), call("c1", "read", path="notes.txt")], says("done"))
        ui.run("hello")
        transcript = self.app.context.transcript
        for index, label in enumerate(("0", "1", "2", "3")):
            transcript.mark(index, label)
        self.assertEqual({"hello": "0", "looking": "1", "read": "2", "done": "3"}, self.marked(ui))

    def test_a_cut_drops_the_marks_after_it_and_another_session_all_of_them(self) -> None:
        ui = self.start(messages=MESSAGES)
        transcript = self.app.context.transcript
        for index in (0, 3, 5):
            transcript.mark(index, f"m{index}")
        ui.run("/rewind 1")  # before "second question", message 4
        self.assertEqual({"first question": "m0", "answer one": "m3"}, self.marked(ui))
        self.assertEqual([(0, "m0"), (3, "m3")], transcript.marks())
        ui.run("/new")
        self.assertEqual(({}, []), (self.marked(ui), transcript.marks()))


class LookTest(CtxBase):
    def test_set_theme_switches_tells_the_extensions_and_saves_on_request(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    colors = {'background': '#0b1622', 'foreground': '#d0e4f5', 'accent': '#4fc3f7'}\n"
            "    minimal.register_theme('ocean', dark=True, **colors)\n"
            "    minimal.register_panel('name', lambda ctx: ctx.theme.name)\n"
            "    @minimal.on('theme_change')\n"
            "    def changed(event):\n"
            "        event['ctx'].show(f\"{event['name']} {event['dark']} {event['ctx'].theme.colors['accent']}\")\n"
        )
        ui = self.start()
        ctx = self.app.context
        self.assertFalse(ctx.set_theme("nope"))
        self.assertTrue(ctx.set_theme("ocean"))
        self.assertEqual("#4fc3f7", ui.until("theme")["colors"]["accent"])
        ui.until("block.put")
        self.bridge.painter.call(lambda: None)  # the redraw that follows the event is done
        self.settled(ui)
        self.assertEqual(["ocean True #4fc3f7"], [b["text"] for b in ui.blocks()])
        drawn = [m["content"]["lines"] for m in ui.seen if m["type"] == "panel"]
        self.assertEqual([[["ocean", ""]]], drawn[-1])
        self.assertEqual("#0b1622", ctx.theme.colors["background"])
        self.assertLessEqual(set(THEME_COLORS), set(ctx.theme.colors))
        with self.assertRaises(TypeError):
            ctx.theme.colors["accent"] = "#000000"  # type: ignore[index]
        self.assertFalse(config.SETTINGS_FILE.exists())
        self.assertTrue(ctx.set_theme("minimal", save=True))
        self.assertEqual({"theme": "minimal"}, json.loads(config.SETTINGS_FILE.read_text()))

    def test_invalidate_from_any_thread_redraws_a_panel_that_has_no_interval(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_panel('p', lambda ctx: (ctx.cwd and open(ctx.cwd + '/count').read()))\n"
        )
        count = self.cwd / "count"
        count.write_text("0")
        ui = self.start()
        count.write_text("7")
        self.later(lambda: [self.app.context.invalidate() for _ in range(5)]).result(WAIT)
        ui.until("panel", name="p", content={"kind": "lines", "lines": [[["7", ""]]]})

    def test_a_draft_an_extension_sets_replaces_what_the_user_typed(self) -> None:
        ui = self.start()
        prompt = self.app.context.ui
        ui.send("draft.changed", text="typed")
        ui.run("/help")  # by then the draft has arrived, and sending a line empties it
        self.assertEqual("", prompt.get_draft())
        prompt.set_draft("hello")
        self.assertEqual("replace", ui.until("draft", text="hello")["how"])
        self.assertEqual("hello", prompt.get_draft())

    def test_keybindings_lists_minimals_keys_and_the_extensions_where_the_user_put_them(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_keybinding('ctrl+o', lambda ctx: None, 'Mark the spot')\n"
        )
        config.SETTINGS_FILE.write_text('{"ui": {"keys": {"toggle_sidebar": "ctrl+t"}}}')
        self.start()
        keys = {k.key: k for k in self.app.context.keybindings()}
        self.assertEqual(("toggle_sidebar", "built-in"), (keys["ctrl+t"].action, keys["ctrl+t"].source))
        self.assertEqual(("Mark the spot", "sample"), (keys["ctrl+o"].description, keys["ctrl+o"].source))
        self.assertNotIn("ctrl+b", keys)

    def test_styles_are_theme_names_and_hex_colours_with_modifiers(self) -> None:
        line = [("a", "bold $code"), ("b", "#ff8800 underline")]
        self.assertEqual(line, styled_line(line))
        for bad in ("$nonsense", "#ff88", "#gggggg"):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "unknown style"):
                styled_line(("x", bad))


class ArgumentsTest(unittest.TestCase):
    """What ``ctx.ui`` checks and passes to whatever frontend shows minimal."""

    def setUp(self) -> None:
        self.frontend = mock.Mock()
        self.ui = UI(SimpleNamespace(frontend=self.frontend))  # type: ignore[arg-type]

    def test_a_timeout_is_a_positive_number_of_seconds_a_thread_can_wait(self) -> None:
        for bad in (0, -1, True, "5", float("inf"), float("nan")):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "timeout must be a number of seconds > 0"):
                self.ui.ask_text("t", timeout=bad)  # type: ignore[arg-type]
        self.assertEqual([], self.frontend.method_calls)
        self.ui.choose("t", [], timeout=1e30)
        self.assertEqual(threading.TIMEOUT_MAX, self.frontend.choose.call_args.kwargs["timeout"])

    def test_pick_refuses_bad_items_and_shows_nothing_when_there_are_none(self) -> None:
        for items in ([("a",)], [("a", "A", "d", "x")], [("a", 1)], [["a", "A"]], ["ab"]):
            with self.subTest(items), self.assertRaisesRegex(ValueError, "pick: items must be"):
                self.ui.pick("t", items)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "'a' is listed twice"):
            self.ui.pick("t", [("a", "A"), ("a", "Again")])
        self.assertIsNone(self.ui.pick("t", []))
        self.assertEqual([], self.frontend.method_calls)

    def test_an_overlay_with_an_unknown_style_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown style"):
            self.ui.overlay([("x", "$nonsense")])


class TranscriptSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.messages = [*MESSAGES]
        self.frontend = mock.Mock()
        app = SimpleNamespace(messages=self.messages, frontend=self.frontend)
        self.transcript = Transcript(app)  # type: ignore[arg-type]

    def test_find_searches_text_calls_and_results_but_not_thinking(self) -> None:
        thinking = {"type": "thinking", "thinking": "secret"}
        self.messages.append({"role": "assistant", "content": [thinking, text("late")]})
        for needle, regex, found in (
            ("needle", False, [1]),
            ("NOTES.TXT", False, [1]),
            ("contents", False, [2]),
            ("question", False, [0, 4]),
            ("secret", False, []),
            ("late", False, [6]),
            ("a.swer", False, []),
            ("answer (one|two)", True, [3, 5]),
            ("ANSWER", True, []),
            ("(?i)ANSWER", True, [3, 5]),
        ):
            with self.subTest(needle):
                self.assertEqual(found, self.transcript.find(needle, regex=regex))
        with self.assertRaisesRegex(ValueError, "text is empty"):
            self.transcript.find("")
        with self.assertRaisesRegex(ValueError, "invalid regular expression"):
            self.transcript.find("(", regex=True)

    def test_an_index_outside_the_messages_is_refused(self) -> None:
        for bad in (-1, 6, True, "1", 1.0):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "message_index"):
                self.transcript.mark(bad)  # type: ignore[arg-type]
        self.assertFalse(self.transcript.scroll_to(99))
        self.assertFalse(self.transcript.scroll_to(-1))
        with self.assertRaisesRegex(ValueError, "must be an integer"):
            self.transcript.scroll_to("1")  # type: ignore[arg-type]
        self.assertEqual([], self.frontend.method_calls)


class Tty(io.StringIO):
    """A stdout that is a terminal."""

    def isatty(self) -> bool:
        return True


class ConsoleTest(unittest.TestCase):
    """The same questions in a plain terminal."""

    def test_a_pick_is_a_numbered_list_and_an_overlay_is_printed(self) -> None:
        console = ConsoleFrontend()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("builtins.input", return_value="2"):
            self.assertEqual("b", console.pick("Which?", [("a", "Alpha", ""), ("b", "Beta", "second")], preview=str))
        self.assertIn("2. Beta  second", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            console.overlay("hello", "Title")
            console.overlay([[("a", "bold"), ("b", "")], [("c", "")]])
        self.assertEqual("\nTitle\nhello\nab\nc\n", out.getvalue())

    def test_a_timeout_cancels_when_stdin_is_a_terminal(self) -> None:
        stdin = SimpleNamespace(isatty=lambda: True, readline=lambda: "yes\n")
        console = ConsoleFrontend()
        with (
            mock.patch("sys.stdin", stdin),
            mock.patch("sys.stdout", Tty()),
            mock.patch("minimal.core.app.select.select", return_value=([], [], [])) as select,
        ):
            self.assertIs(False, console.ask("sure?", timeout=0.5))
            self.assertIsNone(console.ask_text("name", timeout=0.5))
            self.assertIsNone(console.choose("t", [("a", "A")], timeout=0.5))
            self.assertIsNone(console.choose_many("t", [("a", "A", True)], timeout=0.5))
            self.assertEqual(0.5, select.call_args.args[3])
            select.return_value = ([stdin], [], [])
            self.assertTrue(console.ask("sure?", timeout=0.5))

    def test_a_timeout_is_ignored_without_a_terminal(self) -> None:
        with mock.patch("builtins.input", return_value="x"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual("x", ConsoleFrontend().ask_text("name", timeout=0.01))


if __name__ == "__main__":
    unittest.main()
