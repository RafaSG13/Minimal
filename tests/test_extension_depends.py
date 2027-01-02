"""``__depends__`` and ``__conflicts__``: which extensions load, in which order, and what is said of the others."""

from __future__ import annotations

import unittest
from pathlib import Path

from minimal import config
from minimal.extensions import loader, marketplace
from minimal.extensions.metadata import read_metadata
from minimal.extensions.registry import Registry

from tests.bridge_base import BridgeBase

NOTHING = "def register(minimal):\n    pass\n"


class DependsTest(BridgeBase):
    def write(self, name: str, extra: str = "", body: str = NOTHING) -> Path:
        folder = self.root / "home" / "extensions"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name}.py"
        path.write_text(f'"""{name}."""\n__version__ = "1.0"\n__api__ = "3"\n{extra}\n{body}', encoding="utf-8")
        return path

    def load(self) -> tuple[list[str], list[str]]:
        loaded, errors = loader.load_extensions(Registry(), str(self.cwd), config.Settings())
        return [path.stem for path in loaded], errors

    def test_dependencies_load_first(self) -> None:
        self.write("a_app", '__depends__ = ["z_lib"]')
        self.write("z_lib")
        self.write("m_other")
        self.assertEqual((["z_lib", "a_app", "m_other"], []), self.load())

    def test_missing_failed_and_skipped_dependencies_are_told_apart(self) -> None:
        self.write("needs_missing", '__depends__ = ["ghost"]')
        self.write("broken", body="def register(minimal):\n    raise RuntimeError('boom')\n")
        self.write("needs_broken", '__depends__ = ["broken"]')
        self.write("needs_needs", '__depends__ = ["needs_missing"]')
        loaded, errors = self.load()
        self.assertEqual([], loaded)
        for problem in (
            "needs_missing.py: DependencyError: needs 'ghost': install it with /ext",
            "needs_broken.py: DependencyError: needs 'broken', which did not load",
            "needs_needs.py: DependencyError: needs 'needs_missing', which did not load",
            "broken.py: RuntimeError: boom",
        ):
            self.assertIn(problem, "\n".join(errors))

    def test_the_first_of_two_conflicting_extensions_wins_whichever_declares_it(self) -> None:
        for first, second, problem in (
            ("", '__conflicts__ = ["a_one"]', "b_two.py: ConflictError: conflicts with 'a_one', which is already loaded"),
            ('__conflicts__ = ["b_two"]', "", "lists it in __conflicts__"),
        ):
            with self.subTest(problem):
                self.write("a_one", first)
                self.write("b_two", second)
                loaded, errors = self.load()
                self.assertEqual(["a_one"], loaded)
                self.assertIn(problem, errors[0])

    def test_a_cycle_loads_neither(self) -> None:
        self.write("one", '__depends__ = ["two"]')
        self.write("two", '__depends__ = ["one"]')
        loaded, errors = self.load()
        self.assertEqual(([], 2), (loaded, len(errors)))
        self.assertIn("dependency cycle one -> two -> one", errors[0])

    def test_a_bundled_extension_satisfies_a_dependency(self) -> None:
        self.write("uses_tools", '__depends__ = ["marketplace_tools"]')
        self.assertEqual((["uses_tools"], []), self.load())

    def test_malformed_lists_are_errors_and_check_refuses_contradictions(self) -> None:
        with self.assertRaisesRegex(ValueError, r"__depends__ must be a list of extension ids.*got \[1\]"):
            read_metadata(b"__depends__ = [1]\n", "x.py")
        with self.assertRaisesRegex(ValueError, r"__conflicts__ must be a list of extension ids.*got 'a'"):
            read_metadata(b"__conflicts__ = 'a'\n", "x.py")
        me = self.write("me", '__depends__ = ["me"]')
        both = self.write("both", '__depends__ = ["x"]\n__conflicts__ = ["x"]')
        lines, ok = marketplace.check([me, both])
        self.assertFalse(ok)
        self.assertIn("must not list the extension itself (me)", lines[0])
        self.assertIn("x is in both __depends__ and __conflicts__", lines[1])


if __name__ == "__main__":
    unittest.main()
