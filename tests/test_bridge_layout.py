"""What the interface is told of the layout, the status line, the keys and the ``ui.*`` settings, and who gets the terminal."""

from __future__ import annotations

import json
import threading
import unittest

from minimal import config, glyphs

from tests.bridge_base import WAIT, BridgeBase, Interface, text

LAYOUT = """
def register(minimal):
    minimal.register_panel('late', lambda ctx: 'late', 'top', order=5)
    minimal.register_panel('early', lambda ctx: 'early', 'top')
    minimal.register_panel('box', lambda ctx: 'box', 'bottom', title='BOX', collapsible=True)
    minimal.register_panel('notes', lambda ctx: 'notes')
    minimal.register_panel('side', lambda ctx: 'side', 'left')
    minimal.register_status('one', lambda ctx: 'ONE', 'left', order=1)
    minimal.register_status('two', lambda ctx: 'TWO', 'left')
"""


def last(ui: Interface, type: str) -> dict:
    return [m for m in ui.seen if m["type"] == type][-1]


def names(layout: dict) -> dict[str, list[str]]:
    return {area: [p["name"] for p in panels] for area, panels in layout["areas"].items() if panels}


def segments(ui: Interface, side: str) -> list[str]:
    return ["".join(piece for piece, _ in line) for line in last(ui, "status")[side]]


def errors(ui: Interface) -> list[str]:
    return [b["text"] for b in ui.blocks() if b["kind"] == "error"]


class LayoutBase(BridgeBase):
    def configure(self, ui: dict, scope: str = "global") -> None:
        path = config.settings_files(str(self.cwd))[scope]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ui": ui}), encoding="utf-8")


class SettingsTest(LayoutBase):
    def test_a_reload_applies_the_ui_settings_and_another_without_them_goes_back(self) -> None:
        self.extension(LAYOUT)
        ui = self.start()
        before = last(ui, "layout")
        self.assertEqual({"top": ["early", "late"], "bottom": ["box"], "sidebar": ["notes"], "left": ["side"]}, names(before))
        self.assertEqual(
            {"name": "box", "title": "BOX", "collapsible": True, "collapsed": False, "height": None}, before["areas"]["bottom"][0]
        )
        self.assertEqual(("right", None, False), (before["sidebar"], before["sidebar_width"], before["compact"]))
        self.assertEqual((glyphs.PROMPT, "Message, or / for commands"), (before["prompt_glyph"], before["placeholder"]))
        left = segments(ui, "left")
        self.assertLess(left.index("TWO"), left.index("ONE"))
        self.assertTrue(any("fake-1" in segment for segment in left))
        plain = {
            "sidebar": "left", "sidebar_width": 44, "prompt_glyph": "λ", "placeholder": "say it", "preview_lines": 2,
        }  # fmt: skip
        self.configure(
            {
                **plain,
                "density": "compact",
                "composer_max_lines": 3,
                "widgets": {
                    "late": {"order": -1},
                    "early": {"enabled": False},
                    "notes": {"area": "footer", "height": 4},
                    "box": {"title": "Mine", "collapsed": True},
                },
                "status": {"two": {"order": 5}, "path": {"enabled": False}, "model": {"side": "right"}},
            }
        )
        ui.run("/reload")
        after = last(ui, "layout")
        self.assertEqual({"top": ["late"], "bottom": ["box"], "left": ["side"], "footer": ["notes"]}, names(after))
        self.assertEqual(plain, {key: after[key] for key in plain})
        self.assertEqual((True, 3), (after["compact"], after["composer_lines"]))
        self.assertEqual(4, after["areas"]["footer"][0]["height"])
        self.assertEqual(("Mine", True), (after["areas"]["bottom"][0]["title"], after["areas"]["bottom"][0]["collapsed"]))
        self.assertEqual(["ONE", "TWO"], segments(ui, "left"))
        self.assertIn("fake-1", segments(ui, "right")[0])
        self.configure({})
        ui.run("/reload")
        self.assertEqual(before, last(ui, "layout"))
        self.assertEqual(left, segments(ui, "left"))

    def test_a_hidden_sidebar_has_no_panels_and_theirs_do_not_run(self) -> None:
        self.extension(LAYOUT)
        self.configure({"sidebar": "hidden"})
        ui = self.start()
        self.assertEqual(("hidden", []), (last(ui, "layout")["sidebar"], last(ui, "layout")["areas"]["sidebar"]))
        self.assertEqual({"early", "late", "box", "side"}, {m["name"] for m in ui.seen if m["type"] == "panel"})

    def test_settings_that_cannot_be_honoured_are_errors_in_the_transcript(self) -> None:
        self.configure({"widgets": {"ghost": {"order": 1}}, "keys": {"interrupt": "ctrl+e"}})
        ui = self.start()
        panel, key = errors(ui)
        self.assertIn("[ui] ui.widgets: no panel called 'ghost'", panel)
        self.assertIn("[ui] ui.keys[interrupt]: ctrl+e is reserved", key)

    def test_the_ui_command_changes_the_screen_at_once(self) -> None:
        self.extension(LAYOUT)
        ui = self.start()
        before = last(ui, "layout")
        for line in ("sidebar left", "density compact", "hide early", "move notes footer 7", "collapse box", "move two right -1"):
            ui.run(f"/ui {line}")
        after = last(ui, "layout")
        self.assertEqual(("left", True), (after["sidebar"], after["compact"]))
        self.assertEqual({"top": ["late"], "bottom": ["box"], "left": ["side"], "footer": ["notes"]}, names(after))
        self.assertTrue(after["areas"]["bottom"][0]["collapsed"])
        self.assertEqual("TWO", segments(ui, "right")[0])
        ui.run("/ui reset")
        self.assertEqual(before, last(ui, "layout"))


class DrawingTest(LayoutBase):
    def test_a_segment_replaces_the_builtin_one_and_an_unknown_style_is_reported_once(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_status('model', lambda ctx: [('my ', 'bold'), ('model', '$code')], 'left', order=-99)\n"
            "    minimal.register_status('blink', lambda ctx: ('x', 'blink'))\n"
        )
        ui = self.start()
        ui.run("/tools")
        ui.run("/tools")
        self.assertEqual([["my ", "bold"], ["model", "code"]], last(ui, "status")["left"][0])
        self.assertFalse(any("fake-1" in segment for segment in segments(ui, "left")))
        [problem] = errors(ui)
        self.assertIn("[extension] status blink: ", problem)

    def test_what_an_extension_shows_keeps_its_place_among_what_a_command_prints(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    @minimal.command(description='x')\n"
            "    def both(args, ctx):\n"
            "        print('before')\n"
            "        ctx.show('shown\\n')\n"
            "        print('after')\n"
        )
        ui = self.start()
        ui.run("/both")
        self.assertEqual(["before\n", "shown", "after\n"], [b["text"] for b in ui.blocks()])
        self.app.context.show("late", "error")  # from a thread of the extension, with nothing running
        ui.until("block.put")
        self.assertEqual(("error", "late"), (ui.blocks()[-1]["kind"], ui.blocks()[-1]["text"]))


class KeysTest(LayoutBase):
    KEYS = """
def register(minimal):
    @minimal.keybinding('ctrl+o', name='mark')
    def mark(ctx):
        print('marked', ctx.ui.ask('sure?'))

    @minimal.keybinding('f6', description='Breaks')
    def breaks(ctx):
        raise RuntimeError('nope')
"""

    def keys(self, ui: Interface) -> dict[str, str]:
        return {k["id"]: k["key"] for k in last(ui, "layout")["keys"]}

    def test_a_key_runs_like_a_command_and_what_it_raises_is_shown_once(self) -> None:
        self.extension(self.KEYS)
        ui = self.start()
        for _ in range(2):  # the second time, after a reload
            ui.send("key", id="sample:mark")
            ui.send("dialog.answer", id=ui.until("dialog.open", kind="ask")["id"], value=True)
            ui.idle()
            self.assertTrue(ui.blocks()[-1]["text"].endswith("marked True\n"))
            ui.run("/reload")
        ui.send("key", id="sample:Breaks")
        ui.idle()
        self.assertEqual(["[extension] key f6 (sample:Breaks): nope"], errors(ui))

    def test_a_key_does_nothing_while_a_turn_runs(self) -> None:
        self.extension(self.KEYS)
        release = threading.Event()
        ui = self.start(lambda _: [text("x")] if release.wait(WAIT) else [])
        ui.send("submit", text="go")
        ui.until("activity", busy=True)
        ui.send("key", id="sample:Breaks")
        ui.send("submit", text="/tools")
        ui.until("notice", kind="warning")  # the command was refused: the key has been looked at too
        release.set()
        ui.idle()
        self.assertEqual([], errors(ui))

    def test_the_user_gives_keys_to_the_actions_and_to_the_extensions(self) -> None:
        self.extension(self.KEYS)
        ui = self.start()
        default = {"interrupt": "escape", "toggle_sidebar": "ctrl+b", "cycle_mode": "shift+tab"}
        self.assertEqual({**default, "sample:mark": "ctrl+o", "sample:Breaks": "f6"}, self.keys(ui))
        self.configure({"keys": {"toggle_sidebar": "ctrl+t", "sample:mark": "ctrl+g", "sample:Breaks": ""}})
        ui.run("/reload")
        self.assertEqual({**default, "toggle_sidebar": "ctrl+t", "sample:mark": "ctrl+g"}, self.keys(ui))


class TerminalTest(LayoutBase):
    def press(self, ui: Interface, id: str) -> None:
        """Press a ``terminal`` key and let go of the terminal when asked."""
        ui.send("key", id=id)
        ui.until("suspend")
        ui.send("suspended")
        ui.until("resume")

    def test_a_terminal_key_has_the_terminal_the_draft_and_its_result_shown_in_order(self) -> None:
        self.extension(
            "import sys, threading\n"
            "def register(minimal):\n"
            "    @minimal.keybinding('f5', name='pick', terminal=True)\n"
            "    def pick(ctx):\n"
            "        ctx.show(f'{sys.stdout is sys.__stdout__} {threading.current_thread().name != \"minimal-agent\"}')\n"
            "        ctx.show('problem', 'error')\n"
            "        late = threading.Thread(target=ctx.show, args=('from a thread',))\n"
            "        late.start()\n"
            "        late.join()\n"
            "        ctx.ui.set_draft('@src/main.py', append=True)\n"
            "        return ctx.ui.get_draft()\n"
        )
        ui = self.start()
        ui.send("draft.changed", text="look at ")
        self.press(ui, "sample:pick")
        ui.idle()
        self.assertEqual(
            [("output", "True True"), ("error", "problem"), ("output", "from a thread"), ("output", "look at @src/main.py")],
            [(b["kind"], b["text"]) for b in ui.blocks()],
        )
        self.assertEqual(("@src/main.py", "append"), (last(ui, "draft")["text"], last(ui, "draft")["how"]))

    def test_a_terminal_key_that_fails_gives_the_terminal_back_and_one_that_exits_quits(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    minimal.register_keybinding('f5', lambda ctx: 1 / 0, 'boom', terminal=True)\n"
            "    minimal.register_keybinding('f6', lambda ctx: ctx.run_command('/exit'), 'bye', terminal=True)\n"
        )
        ui = self.start()
        self.press(ui, "sample:boom")
        ui.idle()
        self.assertEqual(["[extension] key f5 (sample:boom): division by zero"], errors(ui))
        self.press(ui, "sample:bye")
        self.assertIn("exit", [m["type"] for m in ui.seen])


class CommandsTest(LayoutBase):
    def test_the_commands_of_the_interface_are_builtin_for_extensions_from_the_first_reload(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    builtin = minimal.builtin_commands()\n"
            "    minimal.register_command('known', lambda args, ctx: print('theme' in builtin))\n"
        )
        ui = self.start()
        ui.run("/reload")
        ui.run("/known")
        self.assertTrue(ui.blocks()[-1]["text"].endswith("\nTrue\n"))


if __name__ == "__main__":
    unittest.main()
