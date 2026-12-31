import asyncio
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from textual.widgets import Label, Markdown, SelectionList, Static
from textual.widgets._markdown import MarkdownParagraph

from minimal import config
from minimal.core import session as session_mod
from minimal.core.app import App
from minimal.core.host import Host
from minimal.core.session import Session
from minimal.extensions import loader
from minimal.extensions.registry import LogoSpec, Registry
from minimal.core.git import GitInfo
from minimal.providers.base import Reply
from minimal.ui.commands import register_builtin_commands
from minimal.ui.tui.app import MinimalTui, _outside_event_loop
from minimal.ui.tui.composer import Composer, CommandSuggester
from minimal.ui.tui.markdown import RenderedFence, RenderedQuote
from minimal.ui.tui.screens import ChecklistScreen, ChoiceScreen, ConfirmScreen, PermissionScreen, TextScreen
from minimal.ui.tui.widgets import PanelView, ToolBlock, _edit_diff, logo_content


class StreamingFakeProvider:
    name = "fake"

    def __init__(self, replies):
        self.replies = list(replies)

    def stream(self, **kw):
        reply = self.replies.pop(0)
        for block in reply.content:
            if block["type"] == "text":
                text = block["text"]
                for chunk in (text[: len(text) // 2], text[len(text) // 2 :]):
                    kw["on_text"](chunk)
        return reply


class BlockingFakeProvider:
    """Blocks inside ``stream`` until released, then streams one late chunk."""

    name = "fake"

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()

    def stream(self, **kw):
        self.started.set()
        self.release.wait(5)
        kw["on_text"]("late")
        return Reply(content=[{"type": "text", "text": "late"}], stop_reason="end_turn")


class Counter(Static):
    calls = 0

    def refresh_state(self, ctx):
        Counter.calls += 1
        self.update(f"{len(ctx.messages)} messages")


class LiveRecorder(Static):
    kinds: list[str] = []

    def refresh_live(self, ctx, event):
        LiveRecorder.kinds.append(event["kind"])


class TuiTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for patcher in (
            mock.patch.object(loader, "GLOBAL_EXTENSIONS_DIR", self.tmp / "global"),
            mock.patch.object(config, "SETTINGS_FILE", self.tmp / "settings.json"),
            mock.patch.object(session_mod, "SESSIONS_DIR", self.tmp / "sessions"),
            mock.patch.object(config, "HOME_DIR", self.tmp / "home"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        Counter.calls = 0
        self.core = App(
            registry=Registry(),
            session=Session("t", self.tmp / "t.jsonl"),
            cwd=str(self.tmp),
            auto_approve=False,
            register_commands=register_builtin_commands,
        )
        self.core.reload_extensions()
        self.core.registry.register_widget("counter", lambda ctx: Counter(), area="sidebar")
        self.core.provider_name, self.core.model = "fake", "m"

    def use_replies(self, *replies):
        self.core.provider = StreamingFakeProvider(replies)

    async def submit(self, pilot, text):
        pilot.app.query_one("#prompt", Composer).set_text(text)
        await pilot.press("enter")

    async def wait_until(self, pilot, condition, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await pilot.pause(0.05)
            if condition():
                return
        self.fail("timed out")

    def idle(self, app):
        return lambda: not app.busy

    async def test_turn_streams_and_widget_refreshes(self):
        self.use_replies(Reply(content=[{"type": "text", "text": "Hello **there**"}], stop_reason="end_turn"))
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, self.idle(app))
            users = [str(s.render()) for s in app.query(".user").results(Static)]
            self.assertIn("hi", users)
            self.assertEqual([m.source for m in app.query(Markdown)], ["Hello **there**"])
            sidebar = app.query_one("#sidebar")
            self.assertTrue(sidebar.has_class("-has-widgets"))
            self.assertEqual(len(sidebar.query(Counter)), 1)
            self.assertGreaterEqual(Counter.calls, 2)

    async def test_streamed_text_is_drawn_in_order_around_tool_calls(self):
        call = {"type": "tool_use", "id": "c1", "name": "glob", "input": {"pattern": "*.nope"}}
        self.use_replies(
            Reply(content=[{"type": "text", "text": "Before the call"}, call], stop_reason="tool_use"),
            Reply(content=[{"type": "text", "text": "After the call"}], stop_reason="end_turn"),
        )
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, self.idle(app))
            blocks = [b for b in app.query_one("#transcript").children if isinstance(b, (Markdown, ToolBlock))]
            self.assertEqual([type(b).__name__ for b in blocks], ["TranscriptMarkdown", "ToolBlock", "TranscriptMarkdown"])
            self.assertEqual([blocks[0].source, blocks[2].source], ["Before the call", "After the call"])
            self.assertIs(app.message_widgets[1], blocks[0])  # the index of each reply in the session
            self.assertIs(app.message_widgets[3], blocks[2])

    async def test_streamed_text_is_drawn_while_the_model_is_silent_and_never_waits_for_it(self):
        silent, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        chunks = ["```python\n", *(f"x{i} = {i}\n" for i in range(400))]
        text = "".join(chunks)
        took = []

        class Provider:
            name = "fake"

            def stream(self, **kw):
                started = time.monotonic()
                for chunk in chunks:
                    kw["on_text"](chunk)
                took.append(time.monotonic() - started)
                silent.set()
                release.wait(20)
                return Reply(content=[{"type": "text", "text": text}], stop_reason="end_turn")

        self.core.provider = Provider()
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, silent.is_set)
            # Waiting for the drawing of each chunk took 5 s here: the block is highlighted again for each one.
            self.assertLess(took[0], 1.5)
            await self.wait_until(pilot, lambda: [m.source for m in app.query(Markdown)] == [text])
            self.assertTrue(app.busy)
            release.set()
            await self.wait_until(pilot, self.idle(app))

    async def test_queued_user_message_starts_the_next_turn(self):
        def again(event):
            if len(self.core.messages) < 3:
                event["ctx"].queue_user_message("again")

        self.core.registry.on("turn_end", again)
        text = lambda t: Reply(content=[{"type": "text", "text": t}], stop_reason="end_turn")  # noqa: E731
        self.use_replies(text("one"), text("two"))
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, lambda: len(self.core.messages) == 4 and self.idle(app)())
            users = [str(s.render()) for s in app.query(".user").results(Static)]
        self.assertEqual(users, ["hi", "again"])
        self.assertEqual(self.core.provider.replies, [])
        self.assertIsNone(self.core.take_queued())

    async def test_notify_and_queue_while_idle(self):
        self.use_replies(Reply(content=[{"type": "text", "text": "ok"}], stop_reason="end_turn"))
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            with mock.patch.object(app, "notify") as notify:
                self.core.context.notify("careful", "warning")
            notify.assert_called_once_with("careful", severity="warning", markup=False)
            self.core.context.queue_user_message("from a timer")  # on the UI thread, nothing running
            await self.wait_until(pilot, lambda: len(self.core.messages) == 2 and self.idle(app)())
        self.assertEqual(self.core.messages[0], {"role": "user", "content": "from a timer"})

    async def test_context_widget_returns_the_mounted_extension_widget(self):
        app = MinimalTui(Host(self.core))
        self.assertIsNone(self.core.context.widget("counter"))  # nothing is mounted yet
        async with app.run_test():
            widget = self.core.context.widget("counter")
            self.assertIsInstance(widget, Counter)
            self.assertIs(widget, app.query_one(Counter))
            self.assertIsNone(self.core.context.widget("missing"))

    async def test_escape_interrupts_turn(self):
        provider = self.core.provider = BlockingFakeProvider()
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, provider.started.is_set)
            await pilot.press("escape")
            provider.release.set()
            await self.wait_until(pilot, self.idle(app))
            self.assertEqual(self.core.messages, [])
            errors = [str(s.render()) for s in app.query(".error").results(Static)]
            self.assertTrue(any("interrupted" in e for e in errors), errors)
            self.assertEqual([m.source for m in app.query(Markdown)], [])

    async def test_slow_git_status_does_not_block_the_ui(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_read_git(cwd):
            release.wait(5)
            return GitInfo("feature", dirty=True, unstaged=1)

        app = MinimalTui(Host(self.core))
        status = lambda: str(app.query_one("#status-left", Static).render())  # noqa: E731
        with mock.patch("minimal.core.git.read_git", slow_read_git):
            async with app.run_test() as pilot:
                await pilot.pause(0.1)
                self.assertIn("fake", status())  # drawn while git is still running
                self.assertNotIn("feature", status())
                release.set()
                await self.wait_until(pilot, lambda: "feature *" in status())

    async def test_resumed_session_is_replayed(self):
        self.core.session.messages += [
            {"role": "user", "content": "old question"},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "old answer"},
                    {"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "a.txt"}},
                ],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "1: hi", "is_error": False}],
            },
        ]
        app = MinimalTui(Host(self.core))
        async with app.run_test():
            self.assertEqual([str(s.render()) for s in app.query(".user").results(Static)], ["old question"])
            self.assertEqual([m.source for m in app.query(Markdown)], ["old answer"])
            self.assertTrue(app.query_one(ToolBlock).has_class("-success"))

    async def test_refresh_live_reports_tool_events(self):
        (self.tmp / "a.txt").write_text("hi\n")
        LiveRecorder.kinds = []
        self.core.registry.register_widget("recorder", lambda ctx: LiveRecorder(), area="sidebar")
        self.use_replies(
            Reply(
                content=[{"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "a.txt"}}],
                stop_reason="tool_use",
            ),
            Reply(content=[{"type": "text", "text": "done"}], stop_reason="end_turn"),
        )
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "read it")
            await self.wait_until(pilot, self.idle(app))
            self.assertEqual(LiveRecorder.kinds, ["start", "tool_call", "tool_result"])

    async def test_status_segments_render_and_report_errors(self):
        def boom(ctx):
            raise RuntimeError("no")

        self.core.registry.register_status("cost", lambda ctx: "$1")
        self.core.registry.register_status("boom", boom, side="left")
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            self.assertIn("$1", str(app.query_one("#status-right", Static).render()))
            for _ in range(2):
                await self.submit(pilot, "/tools")
                await self.wait_until(pilot, self.idle(app))
            errors = [str(s.render()) for s in app.query(".error").results(Static)]
            self.assertEqual(len([e for e in errors if "status boom" in e]), 1, errors)

    async def test_status_segments_accept_styled_pieces(self):
        self.core.registry.register_status("s", lambda ctx: ["a", ("b", "warning")])
        self.core.registry.register_status("bad", lambda ctx: [("x", "blink")], side="left")
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            self.assertIn("ab", str(app.query_one("#status-right", Static).render()))
            await pilot.pause()
            errors = [str(s.render()) for s in app.query(".error").results(Static)]
            self.assertEqual(len([e for e in errors if "status bad: unknown style 'blink'" in e]), 1, errors)

    async def test_panel_draws_styled_lines_and_hides_on_none(self):
        registry = self.core.registry
        registry.register_panel("p", lambda ctx: ["hello", [("bad", "error")]])
        registry.register_panel("hidden", lambda ctx: None)
        app = MinimalTui(Host(self.core))
        async with app.run_test():
            views = {v.spec.name: v for v in app.query(PanelView)}
            self.assertEqual(str(views["p"].render()), "hello\nbad")
            self.assertTrue(views["p"].display)
            self.assertFalse(views["hidden"].display)
            self.assertTrue(app.query_one("#sidebar").has_class("-has-widgets"))

    async def test_panel_live_events_and_interval(self):
        events, renders = [], []
        self.core.registry.register_panel("p", lambda ctx: renders.append(1) or "x", live=lambda ctx, e: events.append(e["kind"]))
        self.core.registry.register_panel("tick", lambda ctx: renders.append(2), interval=0.05, area="bottom")
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            self.assertEqual(events, ["end"])
            renders.clear()
            await self.wait_until(pilot, lambda: renders.count(2) > 2)  # a loaded runner may take longer than 0.3 s
            self.assertNotIn(1, renders)

    async def test_failing_panel_is_hidden_and_reported_once(self):
        def boom(ctx):
            raise RuntimeError("no")

        self.core.registry.register_panel("boom", boom, interval=0.05)
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await pilot.pause(0.3)
            self.assertFalse(app.query_one(PanelView).display)
            errors = [str(s.render()) for s in app.query(".error").results(Static)]
            self.assertEqual(len([e for e in errors if "panel boom: no" in e]), 1, errors)

    def app_replying(self, text):
        self.use_replies(Reply(content=[{"type": "text", "text": text}], stop_reason="end_turn"))
        return MinimalTui(Host(self.core))

    async def test_fence_renderer_draws_its_language_only(self):
        self.core.registry.register_renderer("fence:demo", lambda ctx, b: [f"DREW {b['source'].strip()} {b['closed']}"])
        app = self.app_replying("```demo\nx\n```\n\n```python\nprint(1)\n```")
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, self.idle(app))
            texts = {f.language: str(f.query_one("#code-content", Label).render()) for f in app.query(RenderedFence)}
        self.assertEqual(texts["demo"], "DREW x True")
        self.assertEqual(texts["python"], "print(1)")

    async def test_unclosed_fence_is_drawn_closed_after_the_turn(self):
        self.core.registry.register_renderer("fence:demo", lambda ctx, b: [f"closed={b['closed']}"])
        app = self.app_replying("```demo\nx")
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, self.idle(app))
            fence = app.query_one(RenderedFence)
            self.assertEqual(str(fence.query_one("#code-content", Label).render()), "closed=True")

    async def test_alert_renderer_draws_the_marker_paragraph(self):
        self.core.registry.register_renderer("blockquote:alert", lambda ctx, b: [b["alert"] + ":" + b["text"]])
        app = self.app_replying("> [!NOTE] hi\n>\n> more")
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, self.idle(app))
            alert = app.query_one(".alert", Static)
            self.assertEqual(str(alert.render()), "note:hi")
            self.assertTrue(app.query_one(RenderedQuote).has_class("-note"))
            self.assertEqual([str(p.render()) for p in app.query_one(RenderedQuote).query(MarkdownParagraph)], ["more"])

    async def test_tool_renderer_replaces_the_body_and_sees_the_result(self):
        self.core.registry.register_renderer("tool:edit", lambda ctx, b: ["custom" if b["result"] is None else "done"])
        call = {"type": "tool_use", "id": "t1", "name": "edit", "input": {"path": "a", "old_string": "x", "new_string": "y"}}
        app = MinimalTui(Host(self.core))
        async with app.run_test():
            block = ToolBlock(call, str(self.tmp), app._tool_renderer(call))
            self.assertEqual([line.plain for line in block.lines], ["custom"])
            block.finish({"type": "tool_result", "tool_use_id": "t1", "content": "ok", "is_error": False})
            self.assertEqual([line.plain for line in block.lines], ["done"])
            self.assertIsNone(app._tool_renderer({**call, "name": "bash"}))

    async def test_failing_renderer_falls_back_and_is_reported_once(self):
        def boom(ctx, block):
            raise RuntimeError("no")

        self.core.registry.register_renderer("fence:demo", boom)
        app = self.app_replying("```demo\nx\n```")
        async with app.run_test() as pilot:
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, self.idle(app))
            await pilot.pause()
            self.assertEqual(str(app.query_one(RenderedFence).query_one("#code-content", Label).render()), "x")
            errors = [str(s.render()) for s in app.query(".error").results(Static)]
        self.assertEqual(len([e for e in errors if "[extension] renderer fence:demo: no" in e]), 1, errors)

    def test_edit_diff_numbers_and_highlights_changes(self):
        lines = _edit_diff({"old_string": "a\nb = 1\nc", "new_string": "a\nb = 2\nc"}, 10)
        self.assertEqual([line.plain for line in lines], ["10   a", "11 - b = 1", "11 + b = 2", "12   c"])
        removed = lines[1]
        changed = [removed.plain[s.start : s.end] for s in removed.spans if str(s.style) == "$diff-removed reverse"]
        self.assertEqual(changed, ["1"])

    async def test_tool_block_expands_on_click(self):
        output = "\n".join(f"line {i}" for i in range(20))
        self.core.session.messages += [
            {"role": "user", "content": "run"},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "seq"}}],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": output, "is_error": False}],
            },
        ]
        app = MinimalTui(Host(self.core))
        async with app.run_test(size=(100, 50)) as pilot:
            block = app.query_one(ToolBlock)
            self.assertIn("12 earlier lines · click to expand", str(block.render()))
            self.assertNotIn("line 0\n", str(block.render()))
            await pilot.click(ToolBlock)
            self.assertIn("line 0\n", str(block.render()))
            self.assertIn("click to collapse", str(block.render()))

    async def test_command_suggester(self):
        self.core.registry.register_command("thanks", lambda args, app: None)
        suggester = CommandSuggester(Host(self.core))
        self.assertEqual(await suggester.get_suggestion("/th"), "/thanks")
        self.assertEqual(await suggester.get_suggestion("/rel"), "/reload")
        self.assertIsNone(await suggester.get_suggestion("/reload x"))
        self.assertIsNone(await suggester.get_suggestion("hi"))

    def use_write_replies(self):
        self.use_replies(
            Reply(
                content=[{"type": "tool_use", "id": "t1", "name": "write", "input": {"path": "out.txt", "content": "x"}}],
                stop_reason="tool_use",
            ),
            Reply(content=[{"type": "text", "text": "done"}], stop_reason="end_turn"),
        )

    async def test_confirm_modal_allows_tool(self):
        self.use_write_replies()
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "write it")
            await self.wait_until(pilot, lambda: isinstance(app.screen, PermissionScreen))
            self.assertTrue(app.query_one(ToolBlock).has_class("-pending"))
            await pilot.press("enter")  # Allow once is preselected
            await self.wait_until(pilot, self.idle(app))
            self.assertTrue(app.query_one(ToolBlock).has_class("-success"))
        self.assertEqual((self.tmp / "out.txt").read_text(), "x")

    async def test_untrusted_project_extensions_notice_and_trust(self):
        patcher = mock.patch.object(config, "TRUST_FILE", self.tmp / "trusted.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        ext_dir = self.tmp / ".minimal" / "extensions"
        ext_dir.mkdir(parents=True)
        (ext_dir / "hello.py").write_text(
            '__api__ = "2"\ndef register(minimal):\n    minimal.register_tool(name="hello", run=lambda input, ctx: "hi")\n'
        )
        self.core.reload_extensions()
        app = MinimalTui(Host(self.core))
        status = lambda: str(app.query_one("#status-right", Static).render())  # noqa: E731
        async with app.run_test() as pilot:
            self.assertIn("1 untrusted", status())
            self.assertTrue(any("/trust" in o for o in self.outputs(app)), self.outputs(app))
            await self.submit(pilot, "/trust")
            await self.wait_until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
            await pilot.pause(0.1)
            self.assertTrue(any("not trusted yet" in o for o in self.outputs(app)), self.outputs(app))
            await pilot.press("enter")  # Allow is preselected
            await self.wait_until(pilot, self.idle(app))
            self.assertNotIn("untrusted", status())
        self.assertIn("hello", self.core.registry.tools)

    async def test_denied_tool_shows_error(self):
        self.use_write_replies()
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "write it")
            await self.wait_until(pilot, lambda: isinstance(app.screen, PermissionScreen))
            await pilot.press("escape")
            await self.wait_until(pilot, self.idle(app))
            block = app.query_one(ToolBlock)
            self.assertTrue(block.has_class("-error"))
            self.assertIn("denied", str(block.render()))
        self.assertFalse((self.tmp / "out.txt").exists())

    async def test_permission_dialog_offers_session_and_always_with_the_rule(self):
        self.use_write_replies()
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "write it")
            await self.wait_until(pilot, lambda: isinstance(app.screen, PermissionScreen))
            self.assertEqual([v for v, _ in app.screen.choices], ["once", "session", "always", "deny"])
            shown = [str(label.render()) for label in app.screen.query(Label)]
            self.assertTrue(any("write(out.txt)" in s and ".minimal" in s for s in shown), shown)
            await pilot.press("escape")
            await self.wait_until(pilot, self.idle(app))

    async def test_permission_dialog_this_session_allows_the_rule_without_writing_it(self):
        self.use_write_replies()
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "write it")
            await self.wait_until(pilot, lambda: isinstance(app.screen, PermissionScreen))
            await pilot.press("right", "enter")
            await self.wait_until(pilot, self.idle(app))
            await pilot.pause(0.1)
            self.assertTrue(any("for this session" in o for o in self.outputs(app)), self.outputs(app))
        self.assertEqual(self.core.permissions.session, ["write(out.txt)"])
        self.assertFalse((self.tmp / ".minimal" / "settings.local.json").exists())
        self.assertEqual((self.tmp / "out.txt").read_text(), "x")

    async def test_permission_dialog_always_writes_the_rule_and_says_where(self):
        patcher = mock.patch.object(config, "TRUST_FILE", self.tmp / "trusted.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.use_write_replies()
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "write it")
            await self.wait_until(pilot, lambda: isinstance(app.screen, PermissionScreen))
            await pilot.press("right", "right", "enter")
            await self.wait_until(pilot, self.idle(app))
            await pilot.pause(0.1)
            written = [o for o in self.outputs(app) if "Saved the rule write(out.txt)" in o]
            self.assertTrue(written and "settings.local.json" in written[0], self.outputs(app))
        saved = json.loads((self.tmp / ".minimal" / "settings.local.json").read_text())
        self.assertEqual(saved, {"permissions": {"allow": ["write(out.txt)"]}})
        # The rule survives a restart: what the project asks to be trusted for is still what the user trusted.
        layers = config.read_layers(str(self.tmp))[0]
        snapshot = loader.read_project_snapshot(str(self.tmp), config.risky_subset(layers))
        self.assertIsNotNone(snapshot)
        self.assertTrue(self.core.is_trusted(snapshot))
        self.assertEqual([r for r, _ in config.Settings(tuple(layers), True).allow], ["write(out.txt)"])

    async def test_progress_shows_next_to_the_working_indicator_until_the_command_ends(self):
        started, release = threading.Event(), threading.Event()

        def work(args, ctx):
            ctx.progress("step 2 of 3")
            started.set()
            release.wait(5)

        self.core.registry.register_command("work", work)
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "/work")
            await self.wait_until(pilot, started.is_set)
            await pilot.pause(0.2)
            self.assertIn("step 2 of 3", str(app.query_one("#working", Static).render()))
            release.set()
            await self.wait_until(pilot, self.idle(app))
            self.assertIsNone(app.progress_text)

    async def test_rewind_redraws_the_transcript_and_fork_switches_to_a_copy(self):
        self.use_replies(
            Reply(content=[{"type": "text", "text": "first answer"}], stop_reason="end_turn"),
            Reply(content=[{"type": "text", "text": "second answer"}], stop_reason="end_turn"),
        )
        app = MinimalTui(Host(self.core))
        users = lambda: [str(s.render()) for s in app.query(".user").results(Static)]  # noqa: E731
        async with app.run_test() as pilot:
            for line in ("one", "two"):
                await self.submit(pilot, line)
                await self.wait_until(pilot, self.idle(app))
            self.assertEqual(users(), ["one", "two"])
            first = self.core.session.id
            await self.submit(pilot, "/fork")
            await self.wait_until(pilot, self.idle(app))
            self.assertNotEqual(self.core.session.id, first)
            await self.submit(pilot, "/rewind")
            await self.wait_until(pilot, self.idle(app))
            await pilot.pause(0.1)
            self.assertEqual(users(), ["one"])
            self.assertEqual([m["role"] for m in self.core.messages], ["user", "assistant"])
            self.assertEqual(len((self.tmp / "t.jsonl").read_text().splitlines()), 5)  # the old session kept all 4 messages

    async def test_command_output_captured(self):
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "/tools")
            await self.wait_until(pilot, self.idle(app))
            await pilot.pause(0.1)
            outputs = [str(s.render()) for s in app.query(".output").results(Static)]
            self.assertTrue(any("reload_extensions" in o for o in outputs), outputs)

    def outputs(self, app):
        return [str(s.render()) for s in app.query(".output").results(Static)]

    async def test_checklist_dialog(self):
        options = [("a", "A", True), ("b", "B", False)]
        self.core.registry.register_command("pick", lambda args, ctx: print(ctx.ui.choose_many("Pick", options)))
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "/pick")
            await self.wait_until(pilot, lambda: isinstance(app.screen, ChecklistScreen))
            app.screen.query_one(SelectionList).select("b")
            await pilot.press("enter")
            await self.wait_until(pilot, self.idle(app))
            await pilot.pause(0.1)
            self.assertTrue(any("['a', 'b']" in o for o in self.outputs(app)), self.outputs(app))

    async def test_text_dialog_does_not_send_message(self):
        self.core.registry.register_command("name", lambda args, ctx: print(repr(ctx.ui.ask_text("Name"))))
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "/name")
            await self.wait_until(pilot, lambda: isinstance(app.screen, TextScreen))
            await pilot.press("h", "i", "enter")
            await self.wait_until(pilot, self.idle(app))
            await pilot.pause(0.1)
            self.assertTrue(any("'hi'" in o for o in self.outputs(app)), self.outputs(app))
            self.assertEqual(len(app.query(".user")), 0)

    async def test_shift_tab_cycles_modes_and_the_status_line_shows_the_current_one(self):
        self.core.registry.register_mode("plan", description="read only", tools=["read"])
        self.core.registry.register_mode("build", description="everything")
        app = MinimalTui(Host(self.core))
        status = lambda: str(app.query_one("#status-left", Static).render())  # noqa: E731
        async with app.run_test() as pilot:
            await pilot.pause(0.1)
            self.assertNotIn("mode", status())  # no mode: nothing is shown
            for expected in ("plan", "build", None):
                await pilot.press("shift+tab")
                self.assertEqual(self.core.mode, expected)
                if expected is None:
                    self.assertNotIn("mode ", status())
                else:
                    self.assertIn(f"mode {expected}", status())
            self.assertIs(app.focused, app.query_one("#prompt", Composer))  # the focus stayed in the composer

    async def test_mode_change_handler_can_ask_and_the_status_follows_a_later_change(self):
        answers = []
        self.core.registry.register_mode("plan", description="read only", tools=["read"])
        self.core.registry.on("mode_change", lambda e: e["new"] and answers.append(e["ctx"].ui.ask_text("Why?")))
        app = MinimalTui(Host(self.core))
        status = lambda: str(app.query_one("#status-left", Static).render())  # noqa: E731
        async with app.run_test() as pilot:
            await pilot.press("shift+tab")
            await self.wait_until(pilot, lambda: isinstance(app.screen, TextScreen))
            await pilot.press("o", "k", "enter")
            await self.wait_until(pilot, lambda: answers == ["ok"])
            await self.wait_until(pilot, lambda: "mode plan" in status())
            await self.wait_until(pilot, self.idle(app))
            await asyncio.to_thread(self.core.set_mode, None)  # a thread that is not the UI's: the status line follows
            await self.wait_until(pilot, lambda: "mode plan" not in status())

    async def test_shift_tab_still_moves_the_focus_when_no_mode_is_registered(self):
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await pilot.pause(0.1)
            await pilot.press("shift+tab")
            self.assertIsNone(self.core.mode)
            self.assertIsNot(app.focused, app.query_one("#prompt", Composer))

    async def test_shift_tab_does_not_cycle_modes_in_a_dialog_or_while_a_turn_runs(self):
        self.core.registry.register_mode("plan", description="read only")
        self.core.registry.register_command("pick", lambda args, ctx: ctx.ui.choose("Pick", [("a", "A"), ("b", "B")]))
        provider = self.core.provider = BlockingFakeProvider()
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            await self.submit(pilot, "/pick")
            await self.wait_until(pilot, lambda: isinstance(app.screen, ChoiceScreen))
            await pilot.press("shift+tab")
            self.assertIsNone(self.core.mode)
            await pilot.press("escape")
            await self.wait_until(pilot, self.idle(app))
            await self.submit(pilot, "hi")
            await self.wait_until(pilot, provider.started.is_set)
            await pilot.press("shift+tab")  # the prompt is locked while the turn runs
            self.assertIsNone(self.core.mode)
            provider.release.set()
            await self.wait_until(pilot, self.idle(app))
            await pilot.press("shift+tab")
            self.assertEqual(self.core.mode, "plan")

    async def test_theme_command_switches_and_reload_falls_back(self):
        self.core.registry.register_theme("ocean", dark=True, background="#0b1622", foreground="#d0e4f5", accent="#4fc3f7")
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            self.assertEqual(app.theme, "minimal")
            await self.submit(pilot, "/theme")
            await self.wait_until(pilot, lambda: isinstance(app.screen, ChoiceScreen))
            await pilot.press("down", "enter")  # minimal, ocean
            await self.wait_until(pilot, self.idle(app))
            self.assertEqual(app.theme, "ocean")
            await self.submit(pilot, "/theme nord")  # not installed: keeps the current theme
            await self.wait_until(pilot, self.idle(app))
            self.assertEqual(app.theme, "ocean")
            await self.submit(pilot, "/reload")  # rebuilds the registry from disk, where ocean is not
            await self.wait_until(pilot, self.idle(app))
            self.assertEqual(app.theme, "minimal")
            self.assertEqual(list(app.available_themes), ["minimal"])

    def test_logo_half_blocks(self):
        content = logo_content(LogoSpec(["ab.a", "a.bb", "b..."], {"a": "#ff0000", "b": "#00ff00"}))
        self.assertEqual(content.plain, "█▀▄▀\n▀   ")
        self.assertIn("#ff0000 on #00ff00", [str(span.style) for span in content.spans])

    async def test_default_header_is_wordmark(self):
        app = MinimalTui(Host(self.core))
        with mock.patch("minimal.ui.tui.widgets._version", return_value="9.9"):
            async with app.run_test():
                header = app.query_one("Header")
                self.assertTrue(header.has_class("-align-left"))
                wordmark = str(app.query_one("Header .wordmark", Static).render())
                self.assertIn("m i n i m a l", wordmark)
                self.assertTrue(wordmark.endswith("v9.9"), wordmark)
                self.assertNotIn("9.9", str(app.query_one("Header .info", Static).render()))

    async def test_logo_replaces_wordmark_until_reload(self):
        self.core.registry.register_logo(["aa"], {"a": "$accent"}, align="right")
        app = MinimalTui(Host(self.core))
        async with app.run_test() as pilot:
            self.assertTrue(app.query_one("Header").has_class("-align-right"))
            self.assertEqual(len(app.query("Header .wordmark")), 0)
            self.assertEqual(str(app.query_one("Header .logo", Static).render()), "▀▀")
            info = str(app.query_one("Header .info", Static).render())
            self.assertNotIn("minimal", info)
            await self.submit(pilot, "/reload")  # rebuilds the registry from disk, where the logo is not
            await self.wait_until(pilot, self.idle(app))
            self.assertEqual(len(app.query("Header .logo")), 0)
            header = app.query_one("Header")
            self.assertTrue(header.has_class("-align-left"))
            self.assertFalse(header.has_class("-align-right"))
            self.assertIn("m i n i m a l", str(app.query_one("Header .wordmark", Static).render()))

    async def test_terminal_command_can_run_its_own_event_loop(self):
        # A terminal command (e.g. an extension's prompt toolkit) may call asyncio.run on the UI thread.
        async def answer():
            return 42

        loop = asyncio.get_running_loop()
        with _outside_event_loop():
            self.assertEqual(asyncio.run(answer()), 42)
        self.assertIs(asyncio.get_running_loop(), loop)


if __name__ == "__main__":
    unittest.main()
