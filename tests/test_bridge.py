"""The core served to the interface: a real App behind a real socket, driven the way the interface does."""

from __future__ import annotations

import importlib.util
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from minimal import config
from minimal.extensions import components
from minimal.ui import view

from tests.bridge_base import WAIT, BridgeBase, call, says, text


class BridgeTest(BridgeBase):
    # --- starting

    def test_the_first_messages_are_all_the_interface_needs_to_draw(self) -> None:
        ui = self.start()
        kinds = [m["type"] for m in ui.seen]
        for needed in ("theme", "history", "header", "layout", "status", "transcript.reset"):
            self.assertIn(needed, kinds)
        layout = next(m for m in ui.seen if m["type"] == "layout")
        self.assertEqual({area: [] for area in config.UI_AREAS}, layout["areas"])  # bare: nothing until it is installed
        theme = next(m for m in ui.seen if m["type"] == "theme")
        self.assertEqual(("minimal", "#000000", "#ffffff"), (theme["name"], theme["colors"]["background"], theme["colors"]["accent"]))

    def test_a_saved_session_is_sent_as_blocks(self) -> None:
        ui = self.start(
            messages=[
                {"role": "user", "content": "fix it"},
                {"role": "assistant", "content": [text("on it"), call("1", "bash", command="make"), call("2", "bash", command="no")]},
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "1", "content": "built", "is_error": False},
                        {"type": "tool_result", "tool_use_id": "2", "content": "not found", "is_error": True},
                        text("and the docs"),
                    ],
                },
            ]
        )
        blocks = ui.blocks()
        self.assertEqual(["user", "text", "tool", "tool", "user"], [b["kind"] for b in blocks])
        self.assertEqual(["ok", "error"], [b["state"] for b in blocks if b["kind"] == "tool"])
        self.assertEqual([["built", "muted"]], blocks[2]["body"]["lines"][0])
        self.assertEqual("and the docs", blocks[4]["text"])

    # --- a turn

    def test_a_turn_streams_reasoning_text_and_a_call_in_order(self) -> None:
        (self.cwd / "a.txt").write_text("one\ntwo\nthree\n")
        edit = call("e", "edit", path="a.txt", old_string="two", new_string="2")

        def first(on_text: Any) -> list[dict]:
            on_text.thinking("hm")
            on_text("I will ")
            on_text("edit")
            on_text.tool_input("e", "edit", '{"path": "a.txt"')
            return [text("I will edit"), edit]

        ui = self.start(first, says("done"))
        ui.run("go")
        blocks = ui.blocks()
        self.assertEqual(["user", "thinking", "text", "tool", "text"], [b["kind"] for b in blocks])
        self.assertEqual(["I will edit", "done"], [b["text"] for b in blocks if b["kind"] == "text"])
        self.assertTrue(all(b["done"] for b in blocks if b["kind"] in ("text", "thinking")))
        tool = blocks[3]
        self.assertEqual("ok", tool["state"])
        self.assertIn("@@ -2,1 +2,1 @@\n-two\n+2\n", tool["body"]["diff"])
        self.assertTrue(tool["body"]["numbers"])
        states = [m["block"]["state"] for m in ui.seen if m["type"] == "block.put" and m["block"]["kind"] == "tool"]
        self.assertEqual(["writing", "running", "ok"], states)

    def test_a_call_that_was_cut_off_is_taken_away(self) -> None:
        def broken(on_text: Any) -> list[dict]:
            on_text.tool_input("x", "write", '{"path"')
            raise ValueError("bad key")

        ui = self.start(broken)
        ui.run("go")
        self.assertEqual(["user", "error"], [b["kind"] for b in ui.blocks()])

    def test_a_permission_waits_for_the_user_and_a_denial_reaches_the_model(self) -> None:
        ui = self.start(lambda _: [call("b", "bash", command="rm x")], says("ok"), approve=False)
        ui.send("submit", text="go")
        dialog = ui.until("dialog.open", kind="permission")
        self.assertIn("rm x", dialog["title"])
        ui.send("dialog.answer", id=dialog["id"], value="deny")
        ui.idle()
        result = self.provider.requests[1][-1]["content"][0]
        self.assertTrue(result["is_error"])
        self.assertEqual("error", next(b for b in ui.blocks() if b["kind"] == "tool")["state"])

    def test_escape_interrupts_and_a_message_sent_meanwhile_still_goes_out(self) -> None:
        started = threading.Event()

        def slow(on_text: Any) -> list[dict]:
            started.set()
            while True:  # until the interrupt makes on_text raise
                on_text(".")
                time.sleep(0.005)

        ui = self.start(slow, says("second"))
        ui.send("submit", text="first")
        self.assertTrue(started.wait(WAIT))
        ui.send("submit", text="next")
        self.assertEqual(["next"], ui.until("activity", queued=["next"])["queued"])
        ui.send("key", id="interrupt")
        ui.until("activity", interrupting=True)
        ui.until("block.put", block=mock.ANY)
        while not any(b["kind"] == "text" and b["text"] == "second" for b in ui.blocks()):
            ui.idle()
        self.assertEqual(["first", "next"], [b["text"] for b in ui.blocks() if b["kind"] == "user"])

    # --- commands

    def test_a_command_prints_to_the_transcript_and_is_refused_during_a_turn(self) -> None:
        release = threading.Event()
        ui = self.start(lambda _: [text("x")] if release.wait(WAIT) else [])
        ui.run("/tools")
        self.assertIn("bash", ui.blocks()[-1]["text"])
        ui.send("submit", text="go")
        ui.until("activity", busy=True)
        ui.send("submit", text="/tools")
        self.assertIn("commands wait", ui.until("notice", kind="warning")["text"])
        ui.until("draft", text="/tools", how="replace")  # it goes back to the prompt
        release.set()
        ui.idle()

    def test_a_terminal_command_gets_the_terminal_and_gives_it_back(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    @minimal.command(description='x', terminal=True)\n"
            "    def editor(args, ctx):\n"
            "        import sys\n"
            "        return 'real terminal' if sys.stdout is sys.__stdout__ else 'captured'\n"
        )
        ui = self.start()
        ui.send("submit", text="/editor")
        ui.until("suspend")
        ui.send("draft.changed", text="typed meanwhile")
        ui.send("suspended")
        ui.until("resume")
        ui.idle()
        self.assertEqual("real terminal", ui.blocks()[-1]["text"])

    def test_a_command_that_switches_session_replaces_the_transcript(self) -> None:
        ui = self.start(says("hello"))
        ui.run("hi")
        ui.send("submit", text="/new")
        ui.until("transcript.reset", blocks=[])
        ui.idle()

    def test_exit_ends_the_interface(self) -> None:
        ui = self.start()
        ui.send("submit", text="/exit")
        ui.until("exit")

    def test_completions_cover_commands_arguments_and_files(self) -> None:
        (self.cwd / "notes.md").write_text("x")
        ui = self.start()
        ui.send("complete", id=1, text="/rel", cursor=4)
        found = ui.until("completions", id=1)
        self.assertEqual(("command", ["/reload"], "oad"), (found["kind"], found["items"], found["ghost"]))
        ui.send("complete", id=2, text="/theme mi", cursor=9)
        found = ui.until("completions", id=2)
        self.assertEqual(("args", ["minimal"], 7, 9), (found["kind"], found["items"], found["start"], found["end"]))
        ui.send("complete", id=3, text="see @not now", cursor=8)
        found = ui.until("completions", id=3)
        self.assertEqual(("mention", ["notes.md"], 5, 8), (found["kind"], found["items"], found["start"], found["end"]))

    # --- extensions

    def test_panels_status_and_renderers_of_extensions_are_drawn(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    seen = []\n"
            "    minimal.register_panel('count', lambda ctx: [[('calls ', 'muted'), (str(len(seen)), 'bold $code')]],\n"
            "                           live=lambda ctx, e: seen.append(e) if e['kind'] == 'tool_call' else None)\n"
            "    minimal.register_panel('bad', lambda ctx: 1 / 0)\n"
            "    minimal.register_status('hi', lambda ctx: 'hello')\n"
            "    minimal.register_renderer('tool:bash', lambda ctx, b: 'drawn' if b['result'] else None)\n"
        )
        ui = self.start(lambda _: [call("b", "bash", command="true")], says("ok"))
        layout = next(m for m in ui.seen if m["type"] == "layout")
        self.assertEqual(["count", "bad"], [p["name"] for p in layout["areas"]["sidebar"]])
        ui.send("submit", text="go")
        ui.until("panel", name="count", content={"kind": "lines", "lines": [[["calls ", "muted"], ["1", "bold code"]]]})
        ui.idle()
        self.assertEqual([[["drawn", ""]]], next(b for b in ui.blocks() if b["kind"] == "tool")["body"]["lines"])
        errors = [b["text"] for b in ui.blocks() if b["kind"] == "error"]
        self.assertEqual(["[extension] panel bad: division by zero"], errors)  # once, not at every redraw
        self.assertIn([["hello", ""]], [m for m in ui.seen if m["type"] == "status"][-1]["right"])

    def test_components_are_sent_as_a_tree_and_their_functions_run_during_a_turn(self) -> None:
        self.extension(
            "from minimal.api import ui\n"
            "def register(minimal):\n"
            "    done = []\n"
            "    def render(ctx):\n"
            "        return ui.column(\n"
            "            ui.progress(1, 4, '25%', 'success'), None, [('plain', 'dim')],\n"
            "            ui.row(ui.button('stop', lambda ctx: done.append('a'), key='a'), ui.button('stop', lambda ctx: done.append('b'), key='b')),\n"
            "            ui.grid(['x', ('y', '$code')], 2, lambda ctx, index: done.append(index)),\n"
            "            ui.table([['name', ('3', 'dim')]]), ui.chart([1, 2]), ui.button('boom', lambda ctx: 1 / 0), ' '.join(map(str, done)) or None)\n"
            "    minimal.register_panel('p', render)\n"
        )
        release = threading.Event()
        ui = self.start(lambda _: [text("x")] if release.wait(WAIT) else [])
        tree = [m for m in ui.seen if m["type"] == "panel"][-1]["content"]
        self.assertEqual(["progress", "lines", "row", "grid", "table", "chart", "button"], [c["kind"] for c in tree["children"]])
        self.assertEqual({"kind": "progress", "value": 0.25, "label": "25%", "style": "success"}, tree["children"][0])
        self.assertEqual(["a", "b"], [b["action"] for b in tree["children"][2]["children"]])
        self.assertEqual([[["x", ""]], [["y", "code"]]], tree["children"][3]["cells"])
        ui.send("submit", text="go")
        ui.until("activity", busy=True)
        ui.send("action", panel="p", action="b", value=None)
        ui.send("action", panel="p", action="grid", value=1)
        ui.send("action", panel="p", action="boom", value=None)
        ui.send("action", panel="p", action="gone", value=None)
        while ui.until("panel", name="p")["content"]["children"][-1].get("lines") != [[["b 1", ""]]]:
            pass
        release.set()
        ui.idle()
        self.assertIn("[extension] panel p: division by zero", [b["text"] for b in ui.blocks() if b["kind"] == "error"])

    def test_a_component_with_bad_values_says_which(self) -> None:
        for make, problem in (
            (lambda: components.progress(float("nan")), "progress: value"),
            (lambda: components.progress(1, style="blink"), "unknown style"),
            (lambda: components.button("x", None), "on_click must be callable"),  # type: ignore[arg-type]
            (lambda: components.grid(["a"], 0), "columns"),
            (lambda: components.column(3), "expected text"),
        ):
            with self.assertRaisesRegex(ValueError, problem):
                make()

    def test_renderers_draw_their_parts_of_a_finished_text_and_again_when_the_width_changes(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_renderer('fence:chart', lambda ctx, b: [f\"{b['source'].strip()} {b['closed']} {b['width']}\"])\n"
            "    minimal.register_renderer('blockquote:alert', lambda ctx, b: [(f\"{b['alert']}: {b['text']}\", 'warning')])\n"
            "    minimal.register_renderer('fence:bad', lambda ctx, b: 1 / 0)\n"
        )
        source = "Before\n\n```chart\n1 2\n```\nbetween\n> [!NOTE]\n> mind the **gap**\n>\n> more\n\n```bad\nx\n```\n```py\ny\n```"
        ui = self.start(says(source))
        ui.send("width", columns=60)
        ui.send("submit", text="go")
        parts = ui.until("block.parts")["parts"]
        self.assertEqual(
            ["Before\n", [[["1 2 True 60", ""]]], "between", [[["note: mind the gap", "warning"]]]], parts[:4]
        )
        self.assertEqual(">\n> more\n\n```bad\nx\n```\n```py\ny\n```", parts[4])
        ui.send("width", columns=40)
        self.assertEqual([[["1 2 True 40", ""]]], ui.until("block.parts")["parts"][1])
        self.assertIn("[extension] renderer fence:bad: division by zero", [b["text"] for b in ui.blocks() if b["kind"] == "error"])

    def test_markdown_is_cut_only_around_what_can_be_drawn(self) -> None:
        for source, kinds in (
            ("plain\n> quote\n\n    ```chart\n", [None]),
            ("````md\n```chart\n1\n```\n````", ["fence:md"]),
            ("~~~chart\n1", ["fence:chart"]),
            ("```\nno language\n```", [None]),
            ("> [!tip] inline", ["blockquote:alert"]),
            ("", []),
        ):
            with self.subTest(source):
                self.assertEqual(kinds, [block and block["kind"] for _, block in view.split_markdown(source)])

    def test_interrupted_calls_do_not_keep_running_on_the_screen(self) -> None:
        self.extension(
            "import threading\n"
            "def register(minimal):\n"
            "    minimal.register_tool('wait', lambda input, ctx: [ctx.check_cancelled() for _ in iter(lambda: threading.Event().wait(0.01), 1)],"
            " read_only=True)\n"
        )
        ui = self.start(lambda _: [call("1", "wait"), call("2", "wait")])
        ui.send("submit", text="go")
        for _ in range(2):
            ui.until("block.put")
        while sum(b["kind"] == "tool" for b in ui.blocks()) < 2:
            ui.until("block.put")
        ui.send("key", id="interrupt")
        ui.idle()
        self.assertEqual(["error", "error"], [b["state"] for b in ui.blocks() if b["kind"] == "tool"])

    def test_a_dropped_answer_does_not_keep_its_place_in_the_transcript(self) -> None:
        def fails(on_text: Any) -> list[dict]:
            on_text("half")
            raise RuntimeError("down")

        ui = self.start(fails, says("whole"))
        ui.run("one")
        ui.run("two")
        self.app.context.transcript.scroll_to(1)
        whole = next(b for b in ui.blocks() if b.get("text") == "whole")
        ui.until("scroll.to", id=whole["id"])

    def test_a_tool_renderer_may_return_a_component_but_nothing_to_click(self) -> None:
        (self.cwd / "a.txt").write_text("x\n")
        self.extension(
            "from minimal.api import ui\n"
            "def register(minimal):\n"
            "    minimal.register_renderer('tool:read', lambda ctx, b: ui.progress(1, 2) if b['result'] else None)\n"
            "    minimal.register_renderer('tool:glob', lambda ctx, b: ui.button('x', print))\n"
        )
        ui = self.start(lambda _: [call("1", "read", path="a.txt"), call("2", "glob", pattern="*")], says("ok"))
        ui.run("go")
        read, glob = (b for b in ui.blocks() if b["kind"] == "tool")
        self.assertEqual({"kind": "drawn", "node": {"kind": "progress", "value": 0.5, "label": "", "style": "accent"}}, read["body"])
        self.assertNotIn("quiet", read)
        self.assertTrue(glob["quiet"])
        self.assertTrue(any("only a panel or a view" in b["text"] for b in ui.blocks() if b["kind"] == "error"))

    def test_a_panel_gone_after_a_reload_is_taken_off_the_screen(self) -> None:
        source = "def register(minimal):\n    minimal.register_panel('p', lambda ctx: {})\n"
        self.extension(source.format("'old'"))
        ui = self.start()
        self.extension(source.format("None"))
        ui.run("/reload")
        self.assertIsNone([m for m in ui.seen if m["type"] == "panel"][-1]["content"])

    def test_the_palette_runs_a_command_or_goes_on_writing_it(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_command('greet', lambda args, ctx: print('hello'), 'say hello')\n"
            "    minimal.register_command('say', lambda args, ctx: None, 'say it: /say <text>')\n"
        )
        ui = self.start()
        ui.send("key", id="palette")
        dialog = ui.until("dialog.open", kind="pick")
        self.assertIn({"value": "greet", "label": "/greet", "detail": "say hello"}, dialog["options"])
        ui.send("dialog.answer", id=dialog["id"], value="greet")
        ui.until("activity", busy=True)
        ui.idle()
        self.assertIn("hello", ui.blocks()[-1]["text"])
        ui.send("key", id="palette")
        ui.send("dialog.answer", id=ui.until("dialog.open", kind="pick")["id"], value="say")
        ui.until("draft", text="/say ", how="replace")

    def test_every_question_of_ctx_ui_comes_back_with_its_answer(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    @minimal.command(description='x')\n"
            "    def ask(args, ctx):\n"
            "        ui = ctx.ui\n"
            "        print([ui.ask('a?'), ui.choose('b', [('1', 'one')]), ui.choose_many('c', [('x', 'X', False), ('y', 'Y', True)]),\n"
            "               ui.ask_text('d'), ui.pick('e', [('p', 'P')], preview=lambda v: 'about ' + v), ui.ask('late?', timeout=0.05)])\n"
        )
        ui = self.start()
        ui.send("submit", text="/ask")
        for kind, value in (("ask", True), ("choose", "1"), ("choose_many", ["y", "x"]), ("text", " hey "), ("pick", "p")):
            dialog = ui.until("dialog.open", kind=kind)
            if kind == "pick":
                ui.send("dialog.highlight", id=dialog["id"], value="p")
                self.assertEqual("about p", ui.until("dialog.preview")["text"])
            ui.send("dialog.answer", id=dialog["id"], value=value)
        late = ui.until("dialog.open", kind="ask")
        ui.until("dialog.close", id=late["id"])
        ui.idle()
        self.assertEqual("[True, '1', ['x', 'y'], 'hey', 'p', False]", ui.blocks()[-1]["text"].strip())

    def test_reload_sends_a_new_theme_and_layout(self) -> None:
        ui = self.start()
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_theme('sea', dark=True, accent='#00aaff', background='#001020', foreground='#ffffff')\n"
            "    minimal.register_panel('p', lambda ctx: 'here')\n"
        )
        ui.send("submit", text="/reload")
        ui.until("panel", name="p", content={"kind": "lines", "lines": [[["here", ""]]]})
        ui.idle()
        ui.send("submit", text="/theme sea")
        self.assertEqual("#00aaff", ui.until("theme", name="sea")["colors"]["accent"])


class ViewTest(unittest.TestCase):
    def test_an_edit_with_several_replacements_is_one_diff_with_the_files_line_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "f.py").write_text("a\nb\nc\nd\ne\n")
            edits = [{"old_string": "b", "new_string": "B\nB2"}, {"old_string": "e", "new_string": ""}]
            body = view.edit_diff({"path": "f.py", "edits": edits}, tmp)
        assert body is not None
        self.assertEqual(
            "--- a/f.py\n+++ b/f.py\n@@ -2,1 +2,2 @@\n-b\n+B\n+B2\n@@ -5,1 +4,0 @@\n-e\n", body["diff"]
        )

    def test_a_long_diff_is_cut_and_its_last_hunk_still_counts_right(self) -> None:
        new = "\n".join(f"line {i}" for i in range(2 * view.MAX_LINES))
        body = view.edit_diff({"path": "x", "old_string": "", "new_string": new}, "/nowhere")
        assert body is not None
        head, *lines = body["diff"].splitlines()[2:]
        self.assertEqual(f"@@ -0,0 +1,{len(lines)} @@", head)
        self.assertFalse(body["numbers"])

    def test_styles_become_theme_colours(self) -> None:
        self.assertEqual("bold code", view.wire_style("bold $md-code"))
        self.assertEqual("border", view.wire_style("$border-muted"))
        self.assertEqual("#ff8800 underline", view.wire_style("#ff8800 underline"))


class ProtocolTest(unittest.TestCase):
    def test_the_typescript_types_are_up_to_date(self) -> None:
        script = Path(__file__).resolve().parent.parent / "scripts" / "gen_protocol.py"
        spec = importlib.util.spec_from_file_location("gen_protocol", script)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.generate(), module.TARGET.read_text(encoding="utf-8"), "run: uv run scripts/gen_protocol.py")


if __name__ == "__main__":
    unittest.main()
