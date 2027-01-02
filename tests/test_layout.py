"""The layout and the keys without an interface: what extensions register, what ``ui.*`` and ``/ui`` change, ``/help``,
and what ``ctx`` does in a plain console."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest import mock

from minimal import config
from minimal.core import layout
from minimal.core.app import App
from minimal.core.session import Session
from minimal.extensions import loader
from minimal.extensions.registry import Registry, normalize_key
from minimal.ui.commands import register_builtin_commands

from tests.bridge_base import BridgeBase


def nothing(ctx: object) -> None:
    return None


class CoreBase(BridgeBase):
    """Temporary settings and extensions, and an App that nobody draws."""

    def write(self, name: str, body: str) -> None:
        folder = self.root / "home" / "extensions"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.py").write_text(f'"""{name}."""\n__version__ = "1.0"\n__api__ = "3"\n{body}', encoding="utf-8")

    def configure(self, ui: dict, scope: str = "global") -> None:
        path = config.settings_files(str(self.cwd))[scope]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ui": ui}), encoding="utf-8")

    def settings(self) -> config.Settings:
        return config.Settings(tuple(config.read_layers(str(self.cwd))[0]))

    def load(self) -> tuple[Registry, list[str], list[str]]:
        registry = Registry()
        loaded, errors = loader.load_extensions(registry, str(self.cwd), self.settings())
        return registry, [path.stem for path in loaded], errors

    def console(self) -> App:
        app = App(
            registry=Registry(),
            session=Session("t", self.root / "t.jsonl"),
            cwd=str(self.cwd),
            auto_approve=False,
            register_commands=register_builtin_commands,
        )
        app.provider_name, app.model = "fake", "m"
        app.reload_extensions()
        return app

    def command(self, app: App, line: str) -> tuple[str, str]:
        """What ``line`` prints: ``(stdout, stderr)``."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            app.run_command(line)
        return out.getvalue(), err.getvalue()


class KeybindingTest(CoreBase):
    def test_keys_are_validated_and_the_ones_of_the_interface_refused(self) -> None:
        registry = Registry()
        for good in ("ctrl+o", "alt+x", "f5", "Ctrl+Shift+O", "ctrl+alt+left", "insert"):
            registry.register_keybinding(good, nothing)
        self.assertIn("ctrl+shift+o", registry.keybindings)
        for reserved in ("escape", "ctrl+c", "ctrl+q", "enter", "tab", "shift+tab", "up", "ctrl+b", "ctrl+e"):
            with self.assertRaisesRegex(ValueError, "reserved", msg=reserved):
                registry.register_keybinding(reserved, nothing)
        for bad in ("", "ctrl+", "ctr+o", "ctrl+foo", "a", "shift+a", "space", "ctrl+f25", 5):
            with self.assertRaises(ValueError, msg=bad):
                normalize_key(bad)
        with self.assertRaisesRegex(ValueError, "run is required"):
            registry.register_keybinding("ctrl+t", None)  # type: ignore[arg-type]

    def test_the_last_extension_to_bind_a_key_has_it_and_the_loss_is_reported(self) -> None:
        for name in ("first", "second"):
            self.write(name, f"def register(minimal):\n    minimal.register_keybinding('ctrl+o', print, '{name} one')\n")
        registry, loaded, errors = self.load()
        self.assertEqual(["first", "second"], loaded)
        self.assertEqual("second:second one", registry.keybindings["ctrl+o"].id)
        self.assertEqual(1, len(errors))
        self.assertIn("second: key ctrl+o was bound by first's binding 'first one'; replaced", errors[0])

    def test_the_decorator_describes_the_key_with_the_docstring_and_a_reserved_key_is_a_load_error(self) -> None:
        self.write("bad", "def register(minimal):\n    minimal.register_keybinding('escape', print)\n")
        self.write(
            "good",
            "def register(minimal):\n"
            "    @minimal.keybinding('ctrl+o', name='mark', terminal=True)\n"
            "    def mark(ctx):\n"
            "        'Mark the spot.'\n"
            "    minimal.register_keybinding('f6', print, 'plain')\n",
        )
        registry, loaded, errors = self.load()
        self.assertEqual(["good"], loaded)
        self.assertTrue(any("bad.py" in e and "escape is reserved" in e for e in errors), errors)
        mark, plain = registry.keybindings["ctrl+o"], registry.keybindings["f6"]
        self.assertEqual(("Mark the spot.", "good:mark", True), (mark.description, mark.id, mark.terminal))
        self.assertFalse(plain.terminal)

    def test_two_keys_of_one_extension_cannot_share_a_name(self) -> None:
        registry = Registry()
        registry.register_keybinding("ctrl+o", nothing, "same", ext="x")
        with self.assertRaisesRegex(ValueError, r"already names ctrl\+o"):
            registry.register_keybinding("ctrl+t", nothing, "same", ext="x")
        registry.register_keybinding("ctrl+t", nothing, "same", name="other", ext="x")


class KeyMapTest(CoreBase):
    def keys(self, user: dict) -> tuple[dict[str, str | None], str]:
        registry = Registry()
        registry.register_keybinding("ctrl+o", nothing, "Open", ext="e")
        registry.register_keybinding("ctrl+g", nothing, "Go", ext="e")
        self.configure({"keys": user})
        bound, problems = layout.resolve_keys(registry, self.settings())
        return {b.id: b.key for b in bound}, "\n".join(problems)

    def test_actions_and_extension_keys_are_rebound_by_name_or_unbound(self) -> None:
        defaults = {"interrupt": "escape", "toggle_sidebar": "ctrl+b", "cycle_mode": "shift+tab", "e:Open": "ctrl+o", "e:Go": "ctrl+g"}
        self.assertEqual((defaults, ""), self.keys({}))
        mine = {"toggle_sidebar": "ctrl+t", "e:Open": "alt+o", "e:Go": ""}
        self.assertEqual(({**defaults, **mine, "e:Go": None}, ""), self.keys(mine))

    def test_a_key_that_cannot_be_used_is_a_problem_and_the_default_stays(self) -> None:
        defaults, _ = self.keys({})
        keys, problems = self.keys(
            {"interrupt": "ctrl+e", "nope": "ctrl+t", "e:Open": "ctrl+g", "cycle_mode": "shift+tab", "toggle_sidebar": "x"}
        )
        self.assertEqual(defaults, keys)
        for problem in (
            "ui.keys[interrupt]: ctrl+e is reserved",
            "no key action or extension keybinding called 'nope'",
            "e:Open: key ctrl+g is already used by e:Go",
            "ui.keys[toggle_sidebar]: 'x' would steal typing",
        ):
            self.assertIn(problem, problems)


class LayoutTest(CoreBase):
    def resolve(self, ui: dict) -> layout.Layout:
        registry = Registry()
        registry.register_panel("late", nothing, "top", order=5)
        registry.register_panel("early", nothing, "top")
        registry.register_panel("next", nothing, "top")
        registry.register_panel("lefty", nothing, "left")
        registry.register_status("clock", lambda ctx: "t", "right", order=-1)
        registry.register_status("git", lambda ctx: "mine", "left")
        self.configure(ui)
        return layout.resolve(registry, self.settings())

    def test_panels_go_by_order_then_registration_and_the_user_has_the_last_word(self) -> None:
        for widgets, area, names in (
            ({}, "top", ["early", "next", "late"]),
            ({"late": {"order": -1}}, "top", ["late", "early", "next"]),
            ({"early": {"area": "footer"}}, "top", ["next", "late"]),
            ({"early": {"enabled": False}}, "top", ["next", "late"]),
            ({"next": {"area": "left", "order": -2}}, "left", ["next", "lefty"]),
        ):
            with self.subTest(widgets):
                self.assertEqual(names, [p.name for p in self.resolve({"widgets": widgets}).in_area(area)])

    def test_builtin_status_segments_are_moved_hidden_and_replaced_like_any_other(self) -> None:
        found = self.resolve({"status": {"path": {"side": "right", "order": -5}, "model": {"enabled": False}}})
        self.assertEqual(["mode", "git"], [p.name for p in found.segments("left")])
        self.assertEqual(["path", "clock", "context", "extensions", "session"], [p.name for p in found.segments("right")])
        self.assertEqual("extension", found.segments("left")[1].source)

    def test_overrides_of_names_nobody_registered_are_problems(self) -> None:
        panel, status = self.resolve({"widgets": {"ghost": {"enabled": False}}, "status": {"ghost2": {"order": 1}}}).problems
        self.assertIn("ui.widgets: no panel called 'ghost' (known: early, late, lefty, next)", panel)
        self.assertIn("ui.status: no status segment called 'ghost2'", status)

    def test_a_place_that_does_not_exist_and_an_order_that_is_not_an_integer_are_refused(self) -> None:
        registry = Registry()
        for register in (
            lambda: registry.register_panel("p", nothing, "middle"),
            lambda: registry.register_panel("p", nothing, order=True),
            lambda: registry.register_status("s", nothing, "top"),
            lambda: registry.register_status("s", nothing, order=1.5),  # type: ignore[arg-type]
        ):
            with self.assertRaises(ValueError):
                register()


class UiSettingsTest(CoreBase):
    def test_a_wrong_value_is_dropped_and_reported_and_the_others_stay(self) -> None:
        self.configure(
            {
                "sidebar": "middle",
                "sidebar_width": 10,
                "density": "compact",
                "prompt_glyph": "toolong",
                "widgets": {"a": {"area": "nowhere"}},
                "status": {"t": {"side": "top"}},
                "keys": {"x": 1},
            }
        )
        layers, errors = config.read_layers(str(self.cwd))
        self.assertEqual({"ui.density": "compact"}, layers[0].data)
        for key in ("sidebar", "sidebar_width", "prompt_glyph", "widgets", "status", "keys"):
            self.assertEqual(1, sum(f"ui.{key} must be" in e for e in errors), key)

    def test_a_height_is_a_number_of_rows_from_1_to_100(self) -> None:
        for height, problems in ((1, 0), (100, 0), (0, 1), (101, 1), (True, 1), (2.5, 1), ("3", 1), (None, 1)):
            with self.subTest(height=height):
                self.configure({"widgets": {"w": {"height": height}}})
                self.assertEqual(problems, len(config.read_layers(str(self.cwd))[1]))
        self.configure({"status": {"s": {"height": 3}}})  # a segment has none
        self.assertEqual(1, len(config.read_layers(str(self.cwd))[1]))

    def test_overrides_merge_field_by_field_and_other_keys_are_won_by_the_highest_layer(self) -> None:
        self.configure({"sidebar": "left", "sidebar_width": 40, "widgets": {"w": {"order": -1}}})
        self.configure({"sidebar": "hidden", "widgets": {"w": {"area": "top"}}}, "project")
        settings = self.settings()
        self.assertEqual(("hidden", 40), (settings.ui_sidebar, settings.ui_sidebar_width))
        self.assertEqual({"w": {"order": -1, "area": "top"}}, settings.ui_map("ui.widgets"))

    def test_update_global_changes_keys_inside_a_group_and_drops_an_empty_one(self) -> None:
        file = config.SETTINGS_FILE
        file.parent.mkdir(parents=True)
        file.write_text('{"theme": "x", "ui": {"density": "compact"}}')
        config.update_global({"ui.sidebar": "left", "ui.density": None})
        self.assertEqual({"theme": "x", "ui": {"sidebar": "left"}}, json.loads(file.read_text()))
        config.update_global({"ui.sidebar": None, "ui.widgets": None})
        self.assertEqual({"theme": "x"}, json.loads(file.read_text()))
        file.write_text('{"ui": 5}')
        with self.assertRaisesRegex(ValueError, "ui is not a JSON object"):
            config.update_global({"ui.sidebar": "left"})


class UiCommandTest(CoreBase):
    SAMPLE = (
        "def register(minimal):\n"
        "    minimal.register_panel('tasks', lambda ctx: 't', 'sidebar', order=3)\n"
        "    minimal.register_panel('notes', lambda ctx: 'n', 'bottom')\n"
        "    minimal.register_status('clock', lambda ctx: 'CLOCK', 'right')\n"
        "    minimal.register_keybinding('ctrl+o', print, 'Open it')\n"
    )

    def setUp(self) -> None:
        super().setUp()
        self.write("sample", self.SAMPLE)

    def saved(self) -> dict:
        return json.loads(config.SETTINGS_FILE.read_text())

    def test_it_shows_the_layout_and_what_of_it_the_user_changed(self) -> None:
        app = self.console()
        report, _ = self.command(app, "/ui")
        self.assertIn("sidebar right (width default), density normal", report)
        self.assertRegex(report, r"sidebar\n\s+3  tasks  panel  \[extension\]")
        self.assertRegex(report, r"right\n\s+0  clock  \[extension\]")
        self.assertRegex(report, r"ctrl\+o\s+sample:Open it  Open it  \[extension\]")
        self.configure(
            {
                "widgets": {"notes": {"enabled": False}, "tasks": {"area": "footer", "order": 7, "height": 2}},
                "keys": {"cycle_mode": ""},
            }
        )
        app.reload_extensions()
        report, _ = self.command(app, "/ui")
        self.assertRegex(report, r"7  tasks  panel  .*height 2.*\[extension, user: area order height\]")
        self.assertIn("notes  panel of bottom  hidden by you  [extension, user: enabled]", report)
        self.assertRegex(report, r"\(unbound\)\s+cycle_mode .*user: ui\.keys")

    def test_changes_are_saved_and_undone_without_leaving_anything(self) -> None:
        app = self.console()
        for line in (
            "sidebar left", "density compact", "hide notes", "move tasks footer 7", "title tasks To do", "collapse tasks",
            "hide clock", "move session left -3",
        ):  # fmt: skip
            self.assertEqual("", self.command(app, f"/ui {line}")[1])
        tasks = {"area": "footer", "order": 7, "title": "To do", "collapsed": True}
        status = {"clock": {"enabled": False}, "session": {"side": "left", "order": -3}}
        self.assertEqual(
            {"ui": {"sidebar": "left", "density": "compact", "widgets": {"notes": {"enabled": False}, "tasks": tasks}, "status": status}},
            self.saved(),
        )
        self.assertEqual(0o600, config.SETTINGS_FILE.stat().st_mode & 0o777)
        self.command(app, "/ui show notes")
        self.command(app, "/ui reset tasks")
        self.assertEqual({"sidebar": "left", "density": "compact", "status": status}, self.saved()["ui"])
        self.command(app, "/ui reset")
        self.assertEqual({}, self.saved())

    def test_what_it_does_not_understand_is_explained_and_not_saved(self) -> None:
        app = self.console()
        for line, problem in (
            ("hide nothing", "no panel or status segment called 'nothing'; panels: notes, tasks; status segments: clock, context"),
            ("move tasks middle", "tasks goes in one of header, top, bottom, sidebar, left, footer, not 'middle'"),
            ("move clock footer", "clock goes in one of left, right, not 'footer'"),
            ("move tasks top x", "the order must be an integer"),
            ("sidebar up", "/ui sidebar: use one of right, left, hidden"),
            ("collapse clock", "only panels have a heading"),
            ("bogus", "usage: /ui [sidebar"),
        ):
            with self.subTest(line):
                self.assertIn(problem, self.command(app, f"/ui {line}")[1])
        self.assertFalse(config.SETTINGS_FILE.exists())

    def test_it_says_when_the_project_beats_the_change(self) -> None:
        self.configure({"density": "compact"}, "project")
        app = self.console()
        self.assertIn("A project settings file also sets ui.*", self.command(app, "/ui density normal")[0])
        self.assertEqual("compact", app.settings.ui_density)


class HelpTest(CoreBase):
    def setUp(self) -> None:
        super().setUp()
        self.write("marker", "def register(minimal):\n    minimal.register_keybinding('ctrl+o', print, 'Mark the spot')\n")

    def test_it_lists_the_commands_and_then_the_keys_as_they_are_bound(self) -> None:
        self.configure({"keys": {"toggle_sidebar": "ctrl+t", "cycle_mode": ""}})
        out, _ = self.command(self.console(), "/help")
        commands, keys = out.split("Keys:\n")
        self.assertIn("  /model", commands)
        self.assertRegex(keys, r"(?m)^  ctrl\+t\s+show or hide the sidebars$")
        self.assertRegex(keys, r"(?m)^  ctrl\+o\s+Mark the spot  \[marker\]$")
        self.assertNotIn("ctrl+b", keys)
        self.assertNotIn("go to the next mode", keys)

    def test_a_filter_looks_in_names_keys_and_descriptions(self) -> None:
        app = self.console()
        for needle, shown, hidden in (
            ("SIDEBAR", "ctrl+b", "/model"),
            ("ctrl+o", "Mark the spot", "Commands:"),
            ("/mod", "/model", "Keys:"),
            ("zzz", "Nothing matches 'zzz'", "Commands:"),
        ):
            with self.subTest(needle):
                out, _ = self.command(app, f"/help {needle}")
                self.assertIn(shown, out)
                self.assertNotIn(hidden, out)


class ContextTest(CoreBase):
    def test_an_extension_learns_the_builtin_commands_when_it_registers(self) -> None:
        self.write(
            "names",
            "def register(minimal):\n"
            "    minimal.register_command('mine', lambda args, ctx: None)\n"
            "    names = minimal.builtin_commands()\n"
            "    minimal.register_command('help', lambda args, ctx: print(*names))\n",
        )
        out, _ = self.command(self.console(), "/help")
        self.assertLessEqual({"help", "model", "reload"}, set(out.split()))  # replacing one does not take it off the list
        self.assertNotIn("mine", out.split())

    def test_show_prints_in_a_console_without_control_characters(self) -> None:
        ctx = self.console().context
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ctx.show("one\ntwo")
            ctx.show("  \n")
            ctx.show("esc\x1b[31m")
            ctx.show("bad news", "error")
        self.assertEqual(("one\ntwo\nesc\\x1b[31m\n", "bad news\n"), (out.getvalue(), err.getvalue()))
        with self.assertRaisesRegex(ValueError, "show: kind must be one of output, error"):
            ctx.show("x", "warning")
        with self.assertRaisesRegex(ValueError, "text must be a str"):
            ctx.show(None)  # type: ignore[arg-type]

    def test_a_console_has_no_draft(self) -> None:
        ui = self.console().context.ui
        ui.set_draft("hello")
        self.assertEqual("", ui.get_draft())
        with self.assertRaisesRegex(ValueError, "text must be a str"):
            ui.set_draft(5)  # type: ignore[arg-type]

    def test_git_refresh_polls_again_only_if_something_is_polling(self) -> None:
        app = self.console()
        app.context.git_refresh()
        with mock.patch.object(app, "_git") as poller:
            app.context.git_refresh()
        poller.poke.assert_called_once_with()

    def test_only_text_a_terminal_command_returns_is_shown(self) -> None:
        app = self.console()
        for name, result, terminal in (("tty", "got it", True), ("plain", "ignored", False), ("blank", "  ", True), ("none", 5, True)):
            app.registry.register_command(name, lambda args, ctx, result=result: result, "", terminal)
        shown = [self.command(app, f"/{name}") for name in ("tty", "plain", "blank", "none")]
        self.assertEqual([("got it\n", ""), ("", ""), ("", ""), ("", "")], shown)

    def test_the_example_extension_binds_a_key_and_places_a_panel(self) -> None:
        example = Path(__file__).resolve().parent.parent / "extensions" / "example.py"
        registry, errors = Registry(), list[str]()
        loader.load_source(loader.read_extensions([example])[0], registry, config.Settings(), "cli", errors, str(self.cwd))
        self.assertEqual([], errors)
        self.assertEqual([("ctrl+o", "example:stats")], [(s.key, s.id) for s in registry.keybindings.values()])
        self.assertEqual(-10, registry.panels["session"].order)


if __name__ == "__main__":
    unittest.main()
