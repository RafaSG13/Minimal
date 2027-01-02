"""Turns, sessions, questions and tool calls as the interface gets them from the bridge, and what a tool call shows."""

from __future__ import annotations

import base64
import json
import os
import shutil
import tempfile
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from minimal import config, glyphs
from minimal.core import session as session_mod
from minimal.core.git import GitInfo
from minimal.extensions import loader, marketplace
from minimal.extensions.registry import LogoSpec
from minimal.providers.base import image_block
from minimal.ui import view

from tests.bridge_base import WAIT, BridgeBase, Interface, call, says, text
from tests.test_marketplace import GIT_ENV, HELLO, git

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAHnOcQAAAAABJRU5ErkJggg=="
)


def plain(line: list) -> str:
    return "".join(piece for piece, _ in line)


class TurnsBase(BridgeBase):
    def setUp(self) -> None:
        super().setUp()
        for target, name, value in (
            (config, "TRUST_FILE", self.root / "home" / "trusted.json"),
            (session_mod, "SESSIONS_DIR", self.root / "home" / "sessions"),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def texts(self, ui: Interface, kind: str) -> list[str]:
        return [b["text"] for b in ui.blocks() if b["kind"] == kind]

    def settle(self, ui: Interface, type: str, good: Callable[[dict], bool]) -> None:
        """Wait until the last ``type`` message is ``good``. It is drawn by another thread: it may have come already."""
        last = next((m for m in reversed(ui.seen) if m["type"] == type), None)
        while last is None or not good(last):
            last = ui.until(type)

    def until_status(self, ui: Interface, side: str, shown: str, present: bool = True) -> None:
        """Wait for a status line whose ``side`` has ``shown`` in it, or not."""
        self.settle(ui, "status", lambda m: (shown in " ".join(map(plain, m[side]))) == present)

    def until_block(self, ui: Interface, kind: str) -> dict:
        while (block := ui.until("block.put")["block"])["kind"] != kind:
            pass
        return block


class TurnTest(TurnsBase):
    def test_text_is_sent_while_the_model_is_still_answering(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)

        def slow(on_text: Any) -> list[dict]:
            on_text("one ")
            on_text("two")
            release.wait(WAIT)
            return [text("one two")]

        ui = self.start(slow)
        ui.send("submit", text="go")
        ui.until("block.append", text="two")
        self.assertEqual([("one two", False)], [(b["text"], b["done"]) for b in ui.blocks() if b["kind"] == "text"])
        release.set()
        ui.idle()

    def test_a_turn_interrupted_before_the_model_replied_is_forgotten(self) -> None:
        def slow(on_text: Any) -> list[dict]:
            on_text("early")
            self.app.cancelled.wait(WAIT)
            on_text("late")
            return [text("early late")]

        ui = self.start(slow, says("fine"))
        ui.send("submit", text="first")
        self.until_block(ui, "text")
        ui.send("key", id="interrupt")
        ui.until("activity", interrupting=True)
        ui.idle()
        self.assertEqual(["Error: interrupted by the user"], self.texts(ui, "error"))
        self.assertEqual(["early"], self.texts(ui, "text"))
        self.assertEqual([], self.app.messages)
        ui.run("second")
        self.assertEqual([{"role": "user", "content": "second"}], self.provider.requests[1])

    def test_quitting_during_a_turn_stops_it_and_saves_what_it_did(self) -> None:
        def slow(on_text: Any) -> list[dict]:
            self.app.cancelled.wait(WAIT)
            on_text("late")
            return []

        ui = self.start(lambda _: [call("b", "bash", command="echo built")], slow)
        ui.send("submit", text="go")
        while not any(b.get("state") == "ok" for b in ui.blocks()):
            ui.until("block.put")
        ui.send("submit", text="not sent any more")
        ui.until("activity", queued=["not sent any more"])
        ui.send("quit")
        ui.until("exit")
        self.until_block(ui, "error")  # the turn has ended
        *_, result, note = map(json.loads, (self.root / "t.jsonl").read_text().splitlines())
        self.assertIn("built", result["content"][0]["content"])
        self.assertIn("[turn interrupted:", note["content"][0]["text"])
        self.assertEqual(2, len(self.provider.requests))

    def test_messages_of_extensions_wait_for_the_turn_and_go_out_at_once_when_idle(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    def again(event):\n"
            "        if len(event['ctx'].messages) < 3:\n"
            "            event['ctx'].queue_user_message('again')\n"
            "    minimal.on('turn_end', again)\n"
        )
        ui = self.start(says("one"), says("two"), says("three"))
        ui.run("hi")
        self.assertEqual(["hi", "again"], self.texts(ui, "user"))
        self.assertEqual(["one", "two"], self.texts(ui, "text"))
        self.app.context.notify("careful", "warning")
        ui.until("notice", text="careful", kind="warning")
        self.app.context.queue_user_message("from a timer")
        ui.idle()
        self.assertEqual(["hi", "again", "from a timer"], self.texts(ui, "user"))
        self.assertEqual("three", self.texts(ui, "text")[-1])

    def test_progress_of_a_command_shows_until_it_ends(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    @minimal.command(description='x')\n"
            "    def work(args, ctx):\n"
            "        ctx.progress('step 2 of 3')\n"
            "        ctx.ui.ask('go on?')\n"
        )
        ui = self.start()
        ui.send("submit", text="/work")
        self.assertTrue(ui.until("activity", progress="step 2 of 3")["busy"])
        ui.send("dialog.answer", id=ui.until("dialog.open")["id"], value=True)
        self.assertIsNone(ui.until("activity", busy=False)["progress"])


class SessionTest(TurnsBase):
    def test_rewind_sends_the_shorter_transcript_and_fork_goes_on_in_a_copy(self) -> None:
        ui = self.start(says("first answer"), says("second answer"))
        ui.run("one")
        ui.run("two")
        ui.run("/fork")
        self.assertNotEqual("t", self.app.session.id)
        self.assertEqual(["one", "two"], self.texts(ui, "user"))
        ui.run("/rewind")
        self.assertEqual(["one"], self.texts(ui, "user"))
        self.assertEqual(["first answer"], self.texts(ui, "text"))
        saved = (self.root / "t.jsonl").read_text()
        self.assertIn("second answer", saved)  # the session it was copied from keeps everything

    def test_pictures_are_named_and_their_data_never_sent(self) -> None:
        (self.cwd / "p.png").write_bytes(PNG)
        picture = image_block(PNG, "image/png")
        shown = f"[image: image/png, {len(PNG)} bytes]"
        ui = self.start(
            lambda _: [call("2", "read", path="p.png")],
            says("the same pixel"),
            messages=[
                {"role": "user", "content": [text("what is this?"), picture]},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "a pixel", "signature": "s"},
                        call("1", "read", path="p.png"),
                    ],
                },
                {
                    "role": "user",
                    "content": [{"type": "tool_result", "tool_use_id": "1", "content": [text("p.png"), picture]}],
                },
                {"role": "assistant", "content": [text("a red pixel")]},
            ],
        )
        ui.run("look again")
        blocks = ui.blocks()
        self.assertEqual(["user", "thinking", "tool", "text", "user", "tool", "text"], [b["kind"] for b in blocks])
        self.assertEqual([f"attached {shown}"], blocks[0]["notes"])
        for tool in (blocks[2], blocks[5]):
            self.assertEqual("ok", tool["state"])
            self.assertIn(shown, "".join(map(plain, tool["body"]["lines"])))
        self.assertEqual(picture, self.provider.requests[1][-1]["content"][0]["content"][1])  # the model does get it
        self.assertNotIn(picture["source"]["data"], json.dumps(ui.seen))


class PermissionTest(TurnsBase):
    def test_a_refused_call_does_not_run_and_this_session_allows_the_rule_from_then_on(self) -> None:
        write = {"path": "out.txt", "content": "x"}
        ui = self.start(*(lambda _, id=id: [call(id, "write", **write)] for id in "abc"), says("done"), approve=False)
        ui.send("submit", text="write it")
        dialog = ui.until("dialog.open", kind="permission")
        self.assertEqual("write(out.txt)", dialog["rule"])
        self.assertEqual(str(self.cwd / ".minimal" / "settings.local.json"), dialog["saved_in"])
        self.assertEqual(["running"], [b["state"] for b in ui.blocks() if b["kind"] == "tool"])
        ui.send("dialog.answer", id=dialog["id"], value=None)  # escape
        dialog = ui.until("dialog.open", kind="permission")
        self.assertFalse((self.cwd / "out.txt").exists())
        ui.send("dialog.answer", id=dialog["id"], value="session")
        ui.idle()  # the third call asked nothing
        tools = [b for b in ui.blocks() if b["kind"] == "tool"]
        self.assertEqual(["error", "ok", "ok"], [b["state"] for b in tools])
        self.assertIn("denied", plain(tools[0]["body"]["lines"][0]))
        self.assertEqual("x", (self.cwd / "out.txt").read_text())
        self.assertIn("Allowing write(out.txt) for this session", "".join(self.texts(ui, "output")))
        self.assertFalse((self.cwd / ".minimal").exists())

    def test_an_untrusted_project_is_announced_until_trust_loads_it(self) -> None:
        folder = self.cwd / ".minimal" / "extensions"
        folder.mkdir(parents=True)
        (folder / "hello.py").write_text(
            '"""Hello."""\n__version__ = "1.0"\n__api__ = "3"\n'
            "def register(minimal):\n    minimal.register_tool('hello', lambda input, ctx: 'hi')\n"
        )
        ui = self.start()
        self.assertIn("/trust", "".join(self.texts(ui, "warning")))
        self.assertIn("1 untrusted", " ".join(plain(s) for m in ui.seen if m["type"] == "status" for s in m["right"]))
        ui.send("submit", text="/trust")
        dialog = ui.until("dialog.open", kind="ask")
        self.assertIn("hello.py", "".join(self.texts(ui, "output")))  # the scan is there to read before answering
        ui.send("dialog.answer", id=dialog["id"], value=True)
        ui.idle()
        self.until_status(ui, "right", "untrusted", present=False)
        self.assertIn("hello", self.app.registry.tools)


class ModeTest(TurnsBase):
    def test_the_key_cycles_modes_when_idle_and_their_handlers_may_ask(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_mode('plan', description='read only', tools=['read'])\n"
            "    minimal.register_mode('build', description='everything')\n"
            "    def changed(event):\n"
            "        if event['new'] == 'plan':\n"
            "            print('why:', event['ctx'].ui.ask_text('Why?'))\n"
            "    minimal.on('mode_change', changed)\n"
        )
        release = threading.Event()
        self.addCleanup(release.set)
        ui = self.start(lambda _: [text("x")] if release.wait(WAIT) else [])
        ui.send("submit", text="go")
        ui.until("activity", busy=True)
        ui.send("key", id="cycle_mode")  # ignored: a turn is running
        ui.send("submit", text="/tools")
        ui.until("notice", kind="warning")  # so the key was taken before the turn ends
        release.set()
        ui.idle()
        self.assertIsNone(self.app.mode)
        ui.send("key", id="cycle_mode")
        ui.send("dialog.answer", id=ui.until("dialog.open", kind="text")["id"], value="to look")
        ui.until("notice", text="Mode: plan")
        ui.idle()
        self.until_status(ui, "left", "mode plan")
        self.assertEqual("why: to look\n", self.texts(ui, "output")[-1])
        ui.send("key", id="cycle_mode")
        ui.until("notice", text="Mode: build")
        ui.idle()
        self.app.set_mode(None)  # an extension's thread: the status line follows
        self.until_status(ui, "left", "mode ", present=False)


class DrawingTest(TurnsBase):
    def test_a_panel_hears_what_a_turn_does_and_hides_when_it_draws_nothing(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    heard = []\n"
            "    def live(ctx, event):\n"
            "        if event['kind'] == 'start':\n"
            "            heard.clear()\n"
            "        name = event.get('call', {}).get('name', event.get('turn', ''))\n"
            "        heard.append(f\"{event['kind']} {name}\".strip())\n"
            "    def render(ctx):\n"
            "        return ', '.join(heard) if heard[:1] == ['start True'] else None\n"
            "    minimal.register_panel('p', render, live=live)\n"
        )
        ui = self.start(lambda _: [call("g", "glob", pattern="*.nope")], says("none"))
        ui.run("go")
        heard = "start True, tool_call glob, tool_result glob, end"
        self.settle(ui, "panel", lambda m: m["content"] == {"kind": "lines", "lines": [[[heard, ""]]]})
        ui.run("/tools")
        self.settle(ui, "panel", lambda m: m["content"] is None)

    def test_a_panel_with_an_interval_is_redrawn_alone(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    drawn = {'tick': 0, 'other': 0}\n"
            "    def count(name):\n"
            "        drawn[name] += 1\n"
            "        return str(drawn[name])\n"
            "    minimal.register_panel('tick', lambda ctx: count('tick'), interval=0.005)\n"
            "    minimal.register_panel('other', lambda ctx: count('other'))\n"
        )
        ui = self.start()
        ui.run("/tools")
        for _ in range(3):  # what the command redraws may still come
            ui.until("panel", name="tick")
        seen = len(ui.seen)
        for _ in range(5):
            ui.until("panel", name="tick")
        self.assertEqual({"tick"}, {m["name"] for m in ui.seen[seen:] if m["type"] == "panel"})

    def test_a_status_segment_that_fails_is_left_out_and_reported_once(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_status('cost', lambda ctx: ['a', ('b', 'warning')])\n"
            "    minimal.register_status('boom', lambda ctx: 1 / 0, side='left')\n"
            "    minimal.register_status('blink', lambda ctx: [('x', 'blink')], side='left')\n"
        )
        ui = self.start()
        ui.run("/tools")
        ui.run("/tools")
        self.settle(ui, "status", lambda m: [["a", ""], ["b", "warning"]] in m["right"])
        errors = self.texts(ui, "error")
        self.assertEqual(2, len(errors), errors)
        self.assertEqual("[extension] status boom: division by zero", errors[0])
        self.assertIn("[extension] status blink: unknown style 'blink'", errors[1])

    def test_a_slow_git_holds_nothing_up_and_the_branch_shows_when_it_answers(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)

        def read_git(cwd: str) -> GitInfo:
            release.wait(WAIT)
            return GitInfo("feature", dirty=True, unstaged=1)

        with mock.patch("minimal.core.git.read_git", read_git):
            ui = self.start()
            self.until_status(ui, "left", "fake-1")
            self.assertNotIn("feature", json.dumps(ui.seen))
            release.set()
            self.until_status(ui, "left", "feature *")

    def test_a_tool_renderer_draws_the_call_and_its_result_and_a_failing_one_leaves_the_default(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    asked = {'content': 'asked'}\n"
            "    minimal.register_renderer('tool:glob', lambda ctx, b: (b['result'] or asked)['content'])\n"
            "    minimal.register_renderer('tool:bash', lambda ctx, b: 1 / 0)\n"
        )
        (self.cwd / "a.txt").write_text("x")
        ui = self.start(
            lambda _: [call("g", "glob", pattern="*.txt"), call("b", "bash", command="echo hi")], says("ok")
        )
        ui.run("go")
        puts = [m["block"] for m in ui.seen if m["type"] == "block.put" and m["block"]["kind"] == "tool"]
        glob = [plain(b["body"]["lines"][0]) for b in puts if b["name"] == "glob"]
        self.assertEqual(["asked", "a.txt"], glob)
        bash = [b for b in puts if b["name"] == "bash"][-1]
        self.assertEqual([["hi", "muted"]], bash["body"]["lines"][0])
        self.assertEqual(["[extension] renderer tool:bash: division by zero"], self.texts(ui, "error"))

    def test_the_theme_picker_switches_an_unknown_name_does_not_and_a_reload_without_it_falls_back(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    colors = {'background': '#0b1622', 'foreground': '#d0e4f5', 'accent': '#4fc3f7'}\n"
            "    minimal.register_theme('ocean', dark=True, **colors)\n"
        )
        ui = self.start()
        ui.send("submit", text="/theme")
        dialog = ui.until("dialog.open", kind="choose")
        self.assertEqual(["minimal (current)", "ocean"], [o["label"] for o in dialog["options"]])
        self.assertEqual(["#0b1622", "#d0e4f5", "#4fc3f7"], dialog["options"][1]["swatch"][:3])
        ui.send("dialog.answer", id=dialog["id"], value="ocean")
        ui.until("theme", name="ocean")
        ui.idle()
        ui.run("/theme nord")
        self.assertIn("no theme 'nord'", self.texts(ui, "error")[-1])
        self.assertEqual("ocean", self.app.context.theme.name)
        (self.root / "home" / "extensions" / "sample.py").unlink()
        ui.send("submit", text="/reload")
        ui.until("theme", name="minimal")
        ui.idle()

    def test_a_logo_is_the_header_until_a_reload_without_it(self) -> None:
        self.extension("def register(minimal):\n    minimal.register_logo(['aa'], {'a': '#ff0000'}, align='right')\n")
        ui = self.start()
        header = next(m for m in ui.seen if m["type"] == "header")
        self.assertEqual(([[[glyphs.UPPER_HALF, "#ff0000", ""]] * 2], "right"), (header["logo"], header["align"]))
        (self.root / "home" / "extensions" / "sample.py").unlink()
        ui.send("submit", text="/reload")
        ui.until("header", logo=None, align="left")
        ui.idle()


@unittest.skipIf(shutil.which("git") is None, "git is not installed")
class MarketplaceListTest(TurnsBase):
    def test_ext_details_follow_the_highlight_and_unticking_removes_what_is_installed(self) -> None:
        market = self.root / "market"
        (market / "extensions").mkdir(parents=True)
        (market / "extensions" / "hello.py").write_text(HELLO)
        for patcher in (
            mock.patch.dict(os.environ, {**GIT_ENV, "MINIMAL_MARKETPLACE": str(market)}),
            mock.patch.object(marketplace, "CACHE_ROOT", self.root / "cache"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        git("init", "--quiet", "--initial-branch=main", str(market))
        git("add", ".", cwd=market)
        git("commit", "--quiet", "-m", "items", cwd=market)
        installed, _ = marketplace.install("hello")
        self.assertEqual(loader.GLOBAL_EXTENSIONS_DIR / "hello.py", installed)
        ui = self.start()
        ui.send("submit", text="/ext")
        ui.send("dialog.answer", id=ui.until("dialog.open", kind="choose")["id"], value=str(market))
        dialog = ui.until("dialog.open", kind="choose_many")
        self.assertEqual([("extensions/hello", True)], [(o["value"], o["checked"]) for o in dialog["options"]])
        self.assertTrue(dialog["filter"])
        ui.send("dialog.highlight", id=dialog["id"], value="extensions/hello")
        self.assertIn("Say hello.\n\nInstalled: global", ui.until("dialog.preview", value="extensions/hello")["text"])
        ui.send("dialog.answer", id=dialog["id"], value=[])
        ui.idle()
        self.assertFalse(installed.exists())
        self.assertNotIn("hello", self.app.registry.tools)


class ToolViewTest(unittest.TestCase):
    def test_titles_say_what_a_call_is_about_in_one_line(self) -> None:
        for name, inp, title in (
            ("bash", {"command": "make\n  all"}, "$ make all"),
            ("bash", {"command": "x" * 200}, "$ " + "x" * 159 + "…"),
            ("read", {"path": "a.py"}, "read a.py"),
            ("read", {"path": "a.py", "offset": 5, "limit": 10}, "read a.py:5-14"),
            ("read", {"path": "a.py", "offset": 5}, "read a.py:5-"),
            ("write", {"path": "a.py", "content": "1\n2\n"}, "write a.py (2 lines)"),
            ("edit", {"path": "a.py", "edits": [{}, {}]}, "edit a.py (2 edits)"),
            ("grep", {"pattern": "é"}, 'grep {"pattern": "é"}'),
            ("read", {"path": 3}, 'read {"path": 3}'),  # the model got the type wrong
            ("tools", {}, "tools"),
        ):
            with self.subTest(title):
                self.assertEqual(title, plain(view.tool_title({"name": name, "input": inp})))

    def test_a_long_output_keeps_the_end_of_bash_and_the_start_of_the_rest(self) -> None:
        output = "\n".join(f"line {i}" for i in range(view.MAX_LINES + 10))
        for name, tail, first in (("bash", True, "line 10"), ("grep", False, "line 0")):
            with self.subTest(name):
                body: Any = view.result_body({"name": name, "input": {}}, {"content": output, "is_error": False})
                self.assertEqual((tail, view.MAX_LINES + 10), (body["tail"], body["total"]))
                self.assertEqual((view.MAX_LINES, first), (len(body["lines"]), plain(body["lines"][0])))

    def test_a_file_that_was_read_is_code_with_its_line_numbers(self) -> None:
        read = {"name": "read", "input": {"path": "a.py", "offset": 7}}
        body = view.result_body(read, {"content": "7\tif x:\n8\t\ty = 1", "is_error": False})
        self.assertEqual({"kind": "code", "text": "if x:\n    y = 1", "path": "a.py", "start": 7, "total": 2}, body)

    def test_a_change_shows_the_calls_own_body_unless_it_failed(self) -> None:
        write = {"name": "write", "input": {"path": "a.py", "content": "x = 1\n"}}
        body: Any = view.call_body(write, "/nowhere")
        self.assertEqual(("code", "x = 1", 1), (body["kind"], body["text"], body["total"]))
        self.assertIsNone(view.result_body(write, {"content": "Wrote a.py", "is_error": False}))
        failed: Any = view.result_body(write, {"content": "Error: no", "is_error": True})
        self.assertEqual([[("Error: no", "error")]], failed["lines"])

    def test_an_edit_the_model_got_wrong_has_no_diff(self) -> None:
        for inp in (
            {},
            {"path": "a"},
            {"path": "a", "old_string": 1, "new_string": "x"},
            {"path": "a", "edits": ["x"]},
        ):
            with self.subTest(inp):
                self.assertIsNone(view.call_body({"name": "edit", "input": inp}, "/nowhere"))

    def test_an_edit_already_applied_is_found_by_its_new_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "f.py").write_text("a\nb\nnew\n")
            body = view.edit_diff({"path": "f.py", "old_string": "old", "new_string": "new"}, tmp)
        assert body is not None
        self.assertTrue(body["numbers"])
        self.assertIn("@@ -3,1 +3,1 @@\n-old\n+new\n", body["diff"])

    def test_a_logo_draws_two_rows_of_pixels_in_each_line(self) -> None:
        cells = view.logo_cells(LogoSpec(["ab.", "a.b", "b.."], {"a": "#ff0000", "b": "#00ff00"}))
        up, low, red, green = glyphs.UPPER_HALF, glyphs.LOWER_HALF, "#ff0000", "#00ff00"
        blank = (" ", "", "")
        self.assertEqual([[(up, red, red), (up, green, ""), (low, green, "")], [(up, green, ""), blank, blank]], cells)
        [[themed]] = view.logo_cells(LogoSpec(["a", "b"], {"a": "$accent", "b": "$border-muted"}))
        self.assertEqual((up, "accent", "border"), themed)  # names of the theme, which the interface paints


if __name__ == "__main__":
    unittest.main()
