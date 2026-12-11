import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from textual.widgets import Input, Label, OptionList, SelectionList, Static

from minimal.extensions import marketplace
from minimal.ui.tui.ext_screen import ExtensionsScreen
from tests.test_customisation import TuiCustomisationBase
from tests.test_marketplace import GIT_ENV, HELLO, OCEAN, git, remove_tree


def make_marketplace(root: Path, name: str, files: dict[str, str]) -> Path:
    """A bare git repository ``root/<name>.git`` whose main branch holds ``files``."""
    bare, work = root / f"{name}.git", root / f"{name}-work"
    git("init", "--quiet", "--bare", "--initial-branch=main", str(bare))
    git("clone", "--quiet", str(bare), str(work))
    git("checkout", "--quiet", "-b", "main", cwd=work)
    for relative, source in files.items():
        (work / relative).parent.mkdir(parents=True, exist_ok=True)
        (work / relative).write_text(source)
    git("add", ".", cwd=work)
    git("commit", "--quiet", "-m", "items", cwd=work)
    git("push", "--quiet", "origin", "main", cwd=work)
    return bare


class ExtScreenTest(TuiCustomisationBase):
    """``/ext`` in the terminal UI: one screen for the marketplaces and their extensions."""

    def setUp(self):
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        super().setUp()
        env = mock.patch.dict(os.environ, GIT_ENV)  # git needs an identity to commit the marketplaces below
        env.start()
        self.addCleanup(env.stop)
        market_root = Path(tempfile.mkdtemp())
        self.addCleanup(remove_tree, market_root)
        self.alpha = make_marketplace(market_root, "alpha", {"extensions/hello.py": HELLO, "themes/ocean.py": OCEAN})
        self.beta = make_marketplace(market_root, "beta", {"extensions/other.py": HELLO.replace("Say hello", "Say other")})
        for patcher in (
            mock.patch.dict(os.environ, {"MINIMAL_MARKETPLACE": str(self.alpha)}),
            mock.patch.object(marketplace, "DEFAULT_URL", str(market_root / "nowhere.git")),
            mock.patch.object(marketplace, "CACHE_ROOT", self.tmp / "cache"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.write_settings({"marketplaces": [{"name": "beta", "url": str(self.beta)}]})

    async def open_screen(self, pilot) -> ExtensionsScreen:
        pilot.app.submit("/ext")
        await self.wait_until(pilot, lambda: isinstance(pilot.app.screen, ExtensionsScreen) and pilot.app.screen.listed)
        await pilot.pause()
        return pilot.app.screen

    async def open_marketplace(self, pilot, screen, url):
        """Highlight ``url`` on the marketplace list and open it."""
        screen.query_one("#ext-markets", OptionList).highlighted = screen.listed.index(str(url))
        await pilot.press("enter")
        await self.wait_until(pilot, lambda: screen.url == str(url) and screen.fetching is None)
        await pilot.pause()

    def detail(self, screen) -> str:
        return str(screen.query_one("#ext-detail", Static).render())

    async def test_open_a_marketplace_read_details_go_back_and_open_another(self):
        app = self.start()
        async with app.run_test() as pilot:
            screen = await self.open_screen(pilot)
            self.assertEqual(
                screen.listed, [str(self.alpha), marketplace.DEFAULT_URL, str(self.beta), "\x00add"]
            )
            await self.open_marketplace(pilot, screen, self.alpha)
            self.assertEqual(screen.listed, ["extensions/hello", "themes/ocean"])
            self.assertIn("Say hello.", self.detail(screen))
            await pilot.press("down")
            await pilot.pause()
            self.assertIn("Deep blue dark theme.", self.detail(screen))
            self.assertIn("Themes · version 1.0", self.detail(screen))
            await pilot.press("escape")  # back to the list: the screen stays open
            await pilot.pause()
            self.assertIsNone(screen.url)
            self.assertIs(app.screen, screen)
            await self.open_marketplace(pilot, screen, self.beta)
            self.assertEqual(screen.listed, ["extensions/other"])
            self.assertIn("Say other.", self.detail(screen))
            await pilot.press("escape", "escape")
            await self.wait_until(pilot, lambda: not app.busy)
            self.assertNotIsInstance(app.screen, ExtensionsScreen)

    async def test_tab_narrows_the_list_to_a_category_and_ticks_survive_it(self):
        app = self.start()
        async with app.run_test() as pilot:
            screen = await self.open_screen(pilot)
            await self.open_marketplace(pilot, screen, self.alpha)
            await pilot.press("down", "space")  # tick the theme
            await pilot.press("tab")
            await pilot.pause()
            self.assertEqual(screen.listed, ["extensions/hello"])
            await pilot.press("tab")
            await pilot.pause()
            self.assertEqual(screen.listed, ["themes/ocean"])
            self.assertEqual(screen.query_one("#ext-items", SelectionList).selected, ["themes/ocean"])
            await pilot.press("shift+tab", "shift+tab")  # back to all
            await pilot.pause()
            self.assertEqual(screen.listed, ["extensions/hello", "themes/ocean"])
            self.assertEqual(screen.query_one("#ext-items", SelectionList).selected, ["themes/ocean"])
            await pilot.press("escape", "escape")
            await self.wait_until(pilot, lambda: not app.busy)

    async def test_a_marketplace_that_cannot_be_fetched_says_so_and_leaves_the_list(self):
        app = self.start()
        async with app.run_test() as pilot:
            screen = await self.open_screen(pilot)
            screen.query_one("#ext-markets", OptionList).highlighted = screen.listed.index(marketplace.DEFAULT_URL)
            await pilot.press("enter")
            await self.wait_until(pilot, lambda: screen.url is None and screen.fetching is None)
            await pilot.pause()
            self.assertIn("Could not open", str(screen.query_one("#ext-status", Label).render()))
            await pilot.press("escape")
            await self.wait_until(pilot, lambda: not app.busy)

    async def test_add_and_remove_a_marketplace_on_the_list(self):
        gamma = make_marketplace(Path(tempfile.mkdtemp()).resolve(), "gamma", {"extensions/hello.py": HELLO})
        self.addCleanup(remove_tree, gamma.parent)
        app = self.start()
        async with app.run_test() as pilot:
            screen = await self.open_screen(pilot)
            await pilot.press("a")
            await pilot.pause()
            self.assertTrue(screen.query_one("#ext-input", Input).display)
            screen.query_one("#ext-input", Input).value = str(gamma)
            await pilot.press("enter", "enter")  # the URL, then no name
            await self.wait_until(pilot, lambda: str(gamma) in screen.listed)
            self.assertEqual(marketplace.saved_marketplaces(), [str(self.beta), str(gamma)])
            screen.query_one("#ext-markets", OptionList).highlighted = screen.listed.index(str(gamma))
            await pilot.press("d")
            await pilot.pause()
            self.assertNotIn(str(gamma), screen.listed)
            self.assertEqual(marketplace.saved_marketplaces(), [str(self.beta)])
            screen.query_one("#ext-markets", OptionList).highlighted = 0  # $MINIMAL_MARKETPLACE: cannot be removed
            await pilot.press("d")
            await pilot.pause()
            self.assertIn("cannot be removed", str(screen.query_one("#ext-status", Label).render()))
            await pilot.press("escape")
            await self.wait_until(pilot, lambda: not app.busy)

    async def test_applying_installs_then_reopens_in_the_same_marketplace_with_it_installed(self):
        app = self.start()
        async with app.run_test() as pilot:
            screen = await self.open_screen(pilot)
            await self.open_marketplace(pilot, screen, self.alpha)
            await pilot.press("a")  # nothing ticked yet
            await pilot.pause()
            self.assertIs(app.screen, screen)
            self.assertIn("No changes", str(screen.query_one("#ext-status", Label).render()))
            await pilot.press("space", "a")  # tick hello and apply
            await self.wait_until(pilot, lambda: not isinstance(app.screen, ExtensionsScreen))
            await self.wait_until(pilot, lambda: app.screen.query("OptionList").first().option_count == 2)
            await pilot.press("down", "enter")  # install into: this project
            reopened = await self.wait_screen(pilot)
            self.assertEqual(reopened.url, str(self.alpha))
            self.assertTrue((self.cwd / ".minimal" / "extensions" / "hello.py").is_file())
            self.assertIn("Installed: project", self.detail(reopened))
            await pilot.press("escape", "escape")
            await self.wait_until(pilot, lambda: not app.busy)

    async def wait_screen(self, pilot) -> ExtensionsScreen:
        """Wait for the browser to be on screen with its marketplace fetched."""
        await self.wait_until(
            pilot,
            lambda: isinstance(pilot.app.screen, ExtensionsScreen)
            and pilot.app.screen.url is not None
            and pilot.app.screen.fetching is None
            and pilot.app.screen.listed,
        )
        await pilot.pause()
        return pilot.app.screen

    async def test_unticking_an_installed_extension_removes_it(self):
        marketplace.install_release(
            next(e for e in marketplace.catalog(str(self.alpha), str(self.cwd)) if e.listing.name == "hello").release,
            "project",
            str(self.cwd),
        )
        installed = self.cwd / ".minimal" / "extensions" / "hello.py"
        self.assertTrue(installed.is_file())
        app = self.start()
        async with app.run_test() as pilot:
            screen = await self.open_screen(pilot)
            await self.open_marketplace(pilot, screen, self.alpha)
            self.assertEqual(screen.query_one("#ext-items", SelectionList).selected, ["extensions/hello"])
            await pilot.press("space", "a")
            await self.wait_until(pilot, lambda: not installed.exists())
            await self.wait_screen(pilot)
            await pilot.press("escape", "escape")
            await self.wait_until(pilot, lambda: not app.busy)


if __name__ == "__main__":
    unittest.main()
