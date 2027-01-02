"""The ``ui.tsx`` of an extension: trusted, scanned and served as it was reviewed, and what its components do."""

from __future__ import annotations

from pathlib import Path

from minimal.extensions import audit, loader
from tests.bridge_base import BridgeBase

INIT = '''"""Lanes."""
__version__ = "1.0"
__api__ = "3"


def register(minimal):
    got = []
    minimal.register_panel("lanes", lambda ctx: minimal.component("Lanes", {"got": list(got)}, lambda ctx, v: got.append(v)))

    @minimal.command(description="open it")
    def browse(args, ctx):
        print("closed with", ctx.ui.view(lambda ctx: minimal.component("Browser"), "agents"))

    @minimal.command(description="a view that fails")
    def broken(args, ctx):
        print("closed with", ctx.ui.view(lambda ctx: 1 / 0))
'''
UI = 'import { bar } from "./parts/bar.ts"\nexport const Lanes = () => bar\n'


class InterfacesTest(BridgeBase):
    def lanes(self) -> Path:
        folder = self.root / "home" / "extensions" / "lanes"
        (folder / "parts").mkdir(parents=True)
        (folder / "node_modules").mkdir()
        (folder / "__init__.py").write_text(INIT)
        (folder / "ui.tsx").write_text(UI)
        (folder / "parts" / "bar.ts").write_text("export const bar = null\n")
        (folder / "node_modules" / "x.ts").write_text("not ours")
        return folder

    def test_typescript_is_part_of_what_is_trusted_and_scanned(self) -> None:
        folder = self.lanes()
        before = loader.files_digest(loader.read_extensions([folder]))
        bar = folder / "parts" / "bar.ts"
        bar.write_text('import { $ } from "bun"\nexport const bar = fetch(process.env.URL!)\nBun.spawn(["sh"])\n')
        [source] = loader.read_extensions([folder])
        self.assertNotEqual(before, loader.files_digest([source]))
        self.assertEqual({"ui.tsx", "parts/bar.ts"}, set(source.interface))
        report = audit.format_install_report([source])
        self.assertIn("lanes/parts/bar.ts\n    ⚠ runs commands: line 3 Bun.spawn", report)
        self.assertIn("uses the network: line 2 fetch(", report)
        self.assertIn("reads environment variables (where API keys live): line 2 process.env", report)
        self.assertIn("lanes/ui.tsx\n    nothing found", report)

    def test_the_interface_gets_the_reviewed_copy_and_a_new_path_when_it_changes(self) -> None:
        folder = self.lanes()
        ui = self.start()
        [module] = next(m for m in ui.seen if m["type"] == "interfaces")["modules"]
        copy = Path(module["path"])
        self.assertEqual("lanes", module["id"])
        self.assertFalse(copy.is_relative_to(self.root))
        (folder / "ui.tsx").write_text("changed since")
        self.assertEqual(UI, copy.read_text())
        self.assertEqual("export const bar = null\n", (copy.parent / "parts" / "bar.ts").read_text())
        self.assertFalse((copy.parent / "node_modules").exists())

        ui.run("/reload")
        [again] = [m for m in ui.seen if m["type"] == "interfaces"][-1]["modules"]
        self.assertNotEqual(module["path"], again["path"])
        self.assertEqual("changed since", Path(again["path"]).read_text())
        ui.run("/reload")
        [same] = [m for m in ui.seen if m["type"] == "interfaces"][-1]["modules"]
        self.assertEqual(again, same)  # not loaded again: its components keep their state

        ui.send("quit")
        ui.until("exit")
        self.doCleanups()
        self.assertFalse(copy.parent.parent.exists())

    def test_what_a_component_sends_reaches_python_and_it_is_drawn_again(self) -> None:
        self.lanes()
        ui = self.start()
        node = next(m for m in ui.seen if m["type"] == "panel")["content"]
        self.assertEqual(("component", "lanes", "Lanes", {"got": []}), (node["kind"], node["extension"], node["name"], node["props"]))
        ui.send("action", panel="lanes", action=node["action"], value={"row": 2})
        self.assertEqual({"got": [{"row": 2}]}, ui.until("panel", name="lanes")["content"]["props"])
        ui.send("problem", text="lanes: Lanes: boom")
        ui.send("problem", text="lanes: Lanes: boom")
        ui.run("/reload")
        self.assertEqual(1, [b["text"] for b in ui.blocks()].count("[extension] lanes: Lanes: boom"))

    def test_a_view_waits_for_what_it_is_closed_with(self) -> None:
        self.lanes()
        ui = self.start()
        ui.send("submit", text="/browse")
        dialog = ui.until("dialog.open", kind="view", title="agents")
        shown = [m for m in ui.seen if m["type"] == "panel" and m["name"] == dialog["panel"]]
        self.assertEqual("Browser", shown[-1]["content"]["name"])
        ui.send("dialog.answer", id=dialog["id"], value="docs")
        ui.until("panel", name=dialog["panel"], content=None)
        ui.idle()
        ui.run("/broken")
        said = [b["text"].strip() for b in ui.blocks()]
        self.assertIn("closed with docs", said)
        self.assertIn("closed with None", said[-1])
        self.assertTrue(any("division by zero" in text for text in said))

    def test_a_component_needs_a_ui_file_and_json_props(self) -> None:
        self.extension("def register(minimal):\n    minimal.component('X')\n")
        (self.lanes() / "__init__.py").write_text(INIT + "    minimal.component('Lanes', {'path': object()})\n")
        ui = self.start()
        errors = sorted(b["text"] for b in ui.blocks() if b["kind"] == "error")
        lanes, sample = errors
        self.assertIn("component Lanes: props must be JSON values", lanes)
        self.assertIn("component X: sample needs a folder with a ui.tsx", sample)
