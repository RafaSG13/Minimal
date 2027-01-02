"""``ctx.git()``: reading a repository's state, and the one poller the status line and the extensions share."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from minimal.core import git

from tests.bridge_base import WAIT, BridgeBase, Interface


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class ReadGitTest(unittest.TestCase):
    def test_changes_are_counted_by_kind_and_a_plain_folder_has_no_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(git.read_git(tmp))
            # The user's own configuration may have hooks that go on writing to the folder while it is deleted.
            env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}

            def run(*args: str) -> None:
                options = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "maintenance.auto=false"]
                subprocess.run(["git", *options, *args], cwd=tmp, env=env, check=True, capture_output=True)

            run("init", "-q", "-b", "main")
            for name in ("a.txt", "b.txt"):
                Path(tmp, name).write_text("one\n")
            run("add", ".")
            run("commit", "-q", "-m", "init")
            self.assertEqual(git.GitInfo("main"), git.read_git(tmp))
            for name in ("a.txt", "b.txt", "new.txt"):
                Path(tmp, name).write_text("two\n")
            run("add", "b.txt")
            info = git.read_git(tmp)
        assert info is not None
        self.assertEqual((True, 1, 1, 1), (info.dirty, info.staged, info.unstaged, info.untracked))
        self.assertEqual({"a.txt", "b.txt", "new.txt"}, {path for _, path in info.files})


class PollerTest(BridgeBase):
    def test_a_poke_polls_again_and_only_changes_are_reported(self) -> None:
        branches = ["a", "a", "b"]
        seen: list[str | None] = []
        polled, changed = threading.Semaphore(0), threading.Semaphore(0)

        def read(cwd: str) -> git.GitInfo:
            polled.release()
            return git.GitInfo(branches.pop(0) if branches else "b")

        def on_change(info: git.GitInfo | None) -> None:
            seen.append(info and info.branch)
            changed.release()

        poller = git.GitPoller(".", 3600, on_change, read)
        self.addCleanup(poller.stop)
        poller.start()
        self.assertTrue(changed.acquire(timeout=WAIT))
        self.assertTrue(polled.acquire(timeout=WAIT))
        poller.poke()
        self.assertTrue(polled.acquire(timeout=WAIT))  # the second "a"
        poller.poke()
        self.assertTrue(changed.acquire(timeout=WAIT))
        self.assertEqual(["a", "b"], seen)

    def test_the_status_line_and_extensions_share_a_poller_and_follow_it(self) -> None:
        branch = "first"
        threads: set[str] = set()

        def read(cwd: str) -> git.GitInfo:
            threads.add(threading.current_thread().name)
            return git.GitInfo(branch)

        def shows(status: dict, name: str) -> bool:
            return any(name in piece for line in status["left"] for piece, _ in line)

        def until_shown(ui: Interface, name: str) -> None:
            while not shows(ui.until("status"), name):
                pass

        self.extension(
            "def register(minimal):\n"
            "    minimal.register_status('mine', lambda ctx: (g := ctx.git()) and g.branch)\n"
        )
        with mock.patch.object(git, "read_git", read):
            ui = self.start()
            if not any(shows(m, "first") for m in ui.seen if m["type"] == "status"):
                until_shown(ui, "first")
            branch = "second"
            self.app.context.git_refresh()
            until_shown(ui, "second")
            info = self.app.context.git()
        self.assertEqual("second", info and info.branch)
        self.assertEqual({"minimal-git"}, threads)


if __name__ == "__main__":
    unittest.main()
