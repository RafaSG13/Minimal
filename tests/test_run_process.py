"""``ctx.run_process`` and ``ctx.ui.set_terminal_title`` (API 2.6), lazy tools and the ``before_request`` view."""

from __future__ import annotations

import os
import textwrap
import threading
import time
import unittest

from minimal import config
from minimal.core.app import TITLE_POP, TITLE_PUSH, App
from minimal.core.session import Session
from minimal.extensions.registry import Registry, TurnInterrupted
from minimal.providers.base import Reply
from minimal.tools.process import ProcessResult
from minimal.ui.commands import register_builtin_commands
from tests.test_security import TempDirTest


class Recorder:
    """A frontend whose terminal accepts everything (or nothing) and remembers what it was given."""

    def __init__(self, accepts: bool = True) -> None:
        self.written: list[str] = []
        self.accepts = accepts

    def terminal_write(self, data: str) -> bool:
        self.written.append(data)
        return self.accepts

    def __getattr__(self, name):  # every other Frontend method is a no-op
        return lambda *args, **kwargs: None


class ScriptedProvider:
    name = "fake"

    def __init__(self, replies):
        self.replies = list(replies)
        self.offered: list[list[str]] = []
        self.sent: list[list[dict]] = []

    def stream(self, **kw):
        self.offered.append([t["name"] for t in kw["tools"]])
        self.sent.append(list(kw["messages"]))
        reply = self.replies.pop(0)
        return reply(kw) if callable(reply) else reply


def tool_reply(name):
    return Reply(content=[{"type": "tool_use", "id": "1", "name": name, "input": {}}], stop_reason="tool_use")


def text_reply(text):
    return Reply(content=[{"type": "text", "text": text}], stop_reason="end_turn")


class AppTest(TempDirTest):
    def make_app(self, frontend=None) -> App:
        app = App(
            registry=Registry(),
            session=Session("s", self.tmp / "s.jsonl"),
            cwd=str(self.cwd),
            auto_approve=True,
            frontend=frontend or Recorder(accepts=False),
            register_commands=register_builtin_commands,
        )
        self.addCleanup(app.shutdown)
        return app

    def extension(self, name: str, body: str) -> None:
        path = self.home / "extensions" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('__api__ = "2.6"\n' + textwrap.dedent(body))


class RunProcessTest(AppTest):
    def setUp(self):
        super().setUp()
        self.app = self.make_app()
        self.ctx = self.app.context

    def test_returns_the_exit_code_and_both_streams(self):
        result = self.ctx.run_process(["sh", "-c", "echo out; echo err >&2; exit 3"])
        self.assertEqual(result, ProcessResult(3, "out\n", "err\n"))

    def test_input_reaches_stdin(self):
        self.assertEqual(self.ctx.run_process(["cat"], input="hi").stdout, "hi")

    def test_stdin_is_empty_without_input(self):
        self.assertEqual(self.ctx.run_process(["cat"]).stdout, "")

    def test_a_timeout_kills_the_program_and_raises(self):
        started = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, r"^sleep timed out after 0\.3s$"):
            self.ctx.run_process(["sleep", "5"], timeout=0.3)
        self.assertLess(time.monotonic() - started, 2)

    def test_an_interrupt_raises_turn_interrupted(self):
        timer = threading.Timer(0.2, self.app.cancelled.set)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        with self.assertRaises(TurnInterrupted):
            self.ctx.run_process(["sleep", "5"])
        self.assertLess(time.monotonic() - started, 2)

    def test_the_command_wrapper_applies(self):
        self.app.registry.set_command_wrapper(lambda argv, ctx: ["env", "WRAPPED=1", *argv])
        self.assertEqual(self.ctx.run_process(["sh", "-c", "echo $WRAPPED"]).stdout, "1\n")

    def test_a_failing_wrapper_runs_nothing(self):
        marker = self.cwd / "marker"
        self.app.registry.set_command_wrapper(lambda argv, ctx: 1 / 0)
        with self.assertRaisesRegex(RuntimeError, "command wrapper failed"):
            self.ctx.run_process(["touch", str(marker)])
        self.assertFalse(marker.exists())

    def test_saved_keys_are_not_in_the_environment_and_env_is_added(self):
        config.save_key("X_KEY", "s3cret")
        out = self.ctx.run_process(["sh", "-c", 'echo "[$X_KEY][$EXTRA]"'], env={"EXTRA": "yes"}).stdout
        self.assertEqual(out, "[][yes]\n")

    def test_cwd_is_relative_to_the_working_directory_and_must_exist(self):
        (self.cwd / "sub").mkdir()
        self.assertEqual(os.path.basename(self.ctx.run_process(["pwd"], cwd="sub").stdout.strip()), "sub")
        with self.assertRaisesRegex(ValueError, "cwd 'missing' is not a folder"):
            self.ctx.run_process(["pwd"], cwd="missing")

    def test_bad_arguments_are_refused(self):
        for argv in ([], "ls", ["ls", 1]):
            with self.assertRaisesRegex(ValueError, "argv must be a non-empty list of strings"):
                self.ctx.run_process(argv)
        for timeout in (0, -1, True, float("inf"), "5"):
            with self.assertRaisesRegex(ValueError, "timeout must be a number of seconds > 0"):
                self.ctx.run_process(["true"], timeout=timeout)

    def test_a_missing_program_raises_oserror(self):
        with self.assertRaises(OSError):
            self.ctx.run_process(["definitely-not-a-program-xyz"])


class TerminalTitleTest(AppTest):
    def test_the_first_title_saves_the_users_title_and_none_gives_it_back(self):
        frontend = Recorder()
        ctx = self.make_app(frontend).context
        self.assertTrue(ctx.ui.set_terminal_title("a\x07b"))
        ctx.ui.set_terminal_title("c")
        self.assertTrue(ctx.ui.set_terminal_title(None))
        self.assertFalse(ctx.ui.set_terminal_title(None))  # nothing left to give back
        self.assertEqual(frontend.written, [TITLE_PUSH + "\x1b]0;a b\x07", "\x1b]0;c\x07", TITLE_POP])

    def test_the_title_is_one_clean_line_of_at_most_200_characters(self):
        frontend = Recorder()
        ctx = self.make_app(frontend).context
        ctx.ui.set_terminal_title("one \n\t two\x1b[31m   three")
        ctx.ui.set_terminal_title("x" * 500)
        self.assertEqual(frontend.written[0], TITLE_PUSH + "\x1b]0;one two [31m three\x07")
        title = frontend.written[1][len("\x1b]0;") : -1]
        self.assertEqual((len(title), title[-1]), (200, "…"))

    def test_shutdown_restores_the_title_once(self):
        frontend = Recorder()
        app = self.make_app(frontend)
        app.context.ui.set_terminal_title("a")
        app.shutdown()
        app.shutdown()
        self.assertEqual(frontend.written.count(TITLE_POP), 1)

    def test_a_title_a_disposer_sets_last_is_restored_too(self):
        frontend = Recorder()
        app = self.make_app(frontend)
        app.registry.on_dispose(lambda: app.context.ui.set_terminal_title("bye"))
        app.shutdown()
        self.assertEqual(frontend.written, [TITLE_PUSH + "\x1b]0;bye\x07", TITLE_POP])

    def test_without_a_terminal_nothing_is_saved_to_restore(self):
        frontend = Recorder(accepts=False)
        app = self.make_app(frontend)
        self.assertFalse(app.context.ui.set_terminal_title("a"))
        app.shutdown()
        self.assertEqual(len(frontend.written), 1)  # no pop


class LazyToolsTest(AppTest):
    def test_a_tool_registered_by_a_thread_after_register_is_offered_from_the_next_request(self):
        go, done = self.cwd / "go", self.cwd / "done"
        self.extension(
            "lazy.py",
            f"""
            import pathlib, threading, time

            def register(minimal):
                def later():
                    while not pathlib.Path({str(go)!r}).exists():
                        time.sleep(0.01)
                    minimal.register_tool("late", lambda input, ctx: "late ran", description="d")
                    pathlib.Path({str(done)!r}).write_text("x")
                threading.Thread(target=later, daemon=True).start()
            """,
        )
        app = self.make_app()
        self.assertEqual(app.reload_extensions()[1], [])
        provider = app.provider = ScriptedProvider([])

        def after_first(kw):
            go.write_text("x")
            deadline = time.monotonic() + 5
            while not done.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            return text_reply("one")

        provider.replies = [after_first, tool_reply("late"), text_reply("two")]
        app.run_turn("go")  # request 1 is sent without the tool; registering happens while it runs
        app.run_turn("again")
        self.assertNotIn("late", provider.offered[0])
        self.assertIn("late", provider.offered[1])
        results = [b for m in app.messages if isinstance(m["content"], list) for b in m["content"]]
        self.assertIn("late ran", [b.get("content") for b in results if b.get("type") == "tool_result"])

    def test_a_reloaded_extensions_old_object_cannot_register(self):
        self.extension("keep.py", "def register(minimal):\n    import builtins\n    builtins._kept_facade = minimal\n")
        app = self.make_app()
        self.addCleanup(lambda: delattr(__import__("builtins"), "_kept_facade"))
        app.reload_extensions()
        old = __import__("builtins")._kept_facade
        old.register_tool("fine", lambda input, ctx: "")  # still loaded
        app.reload_extensions()
        with self.assertRaisesRegex(RuntimeError, "was unloaded"):
            old.register_tool("stale", lambda input, ctx: "")
        self.assertNotIn("stale", app.registry.tools)


class BeforeRequestTest(AppTest):
    def test_turn_interrupted_from_a_handler_sends_no_request(self):
        app = self.make_app()
        provider = app.provider = ScriptedProvider([text_reply("never")])

        def stop(event):
            raise TurnInterrupted()

        app.registry.on("before_request", stop)
        app.run_turn("go")
        self.assertEqual(provider.sent, [])
        self.assertNotIn("never", str(app.messages))

    def test_a_returned_view_is_not_added_to_the_history(self):
        app = self.make_app()
        provider = app.provider = ScriptedProvider([text_reply("a"), text_reply("b")])
        view = [{"role": "user", "content": "VIEW"}]
        app.registry.on("before_request", lambda event: {"messages": view})
        app.run_turn("real")
        app.run_turn("real 2")
        self.assertEqual(provider.sent, [view, view])
        self.assertEqual([m["content"] for m in app.messages if m["role"] == "user"], ["real", "real 2"])


if __name__ == "__main__":
    unittest.main()
