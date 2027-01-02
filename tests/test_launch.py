"""The interface as a child process: started, served and cleaned up, with small scripts in its place."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from minimal import config
from minimal.core.app import App
from minimal.core.host import Host
from minimal.core.session import Session
from minimal.extensions import loader
from minimal.extensions.registry import Registry
from minimal.ui import launch, protocol
from minimal.ui.commands import register_builtin_commands

PREAMBLE = f"""#!{sys.executable}
import json, os, socket, sys
sock = socket.socket(fileno=int(os.environ["{protocol.FD_VARIABLE}"]))
lines = sock.makefile("r")
def send(**m): sock.sendall(json.dumps(m).encode() + b"\\n")
def until(type):
    for line in lines:
        m = json.loads(line)
        if m["type"] == type: return m
"""


class PackageTest(unittest.TestCase):
    def test_minimal_asks_for_the_interface_that_speaks_its_protocol(self) -> None:
        root = Path(__file__).resolve().parents[1]
        interface = tomllib.loads((root / "ui" / "package" / "pyproject.toml").read_text())["project"]
        self.assertEqual(str(protocol.VERSION), interface["version"].split(".")[0])
        asked = tomllib.loads((root / "pyproject.toml").read_text())["project"]["dependencies"]
        self.assertIn(f"mnml-agent-ui>={protocol.VERSION}.0,<{protocol.VERSION + 1}", asked)


class LaunchTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for target, name, value in (
            (config, "HOME_DIR", self.root / "home"),
            (config, "SETTINGS_FILE", self.root / "home" / "settings.json"),
            (loader, "GLOBAL_EXTENSIONS_DIR", self.root / "home" / "extensions"),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_with(self, script: str) -> tuple[int, str]:
        """Run ``script`` as the interface; the exit status and what the user reads on stderr."""
        program = self.root / "interface"
        program.write_text(PREAMBLE + script)
        program.chmod(0o755)
        app = App(
            registry=Registry(),
            session=Session("t", self.root / "t.jsonl"),
            cwd=str(self.root),
            auto_approve=True,
            register_commands=register_builtin_commands,
        )
        app.reload_extensions()
        app.provider_name, app.model = "fake", "fake-1"
        app.registry.register_theme("sea", dark=True, background="#001020", foreground="#ffffff", accent="#00aaff")
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {launch.COMMAND_VARIABLE: str(program)}), contextlib.redirect_stderr(stderr):
            return launch.run_interface(Host(app)), stderr.getvalue()

    def test_the_interface_quits_and_the_theme_it_was_left_in_is_kept(self) -> None:
        status, said = self.run_with(
            f"send(type='ready', version={protocol.VERSION})\n"
            "until('activity')\nwhile until('activity')['busy']: pass\n"
            "send(type='submit', text='/theme sea')\nwhile not until('activity')['busy']: pass\nwhile until('activity')['busy']: pass\n"
            "send(type='submit', text='/exit')\nuntil('exit')\n"
        )
        self.assertEqual((0, ""), (status, said))
        self.assertIn('"sea"', config.SETTINGS_FILE.read_text())

    def test_an_interface_that_dies_is_an_error_that_shows_what_it_said(self) -> None:
        status, said = self.run_with("print('boom', file=sys.stderr)\nsys.exit(3)\n")
        self.assertEqual(1, status)
        self.assertIn("exit status 3", said)
        self.assertIn("minimal -c", said)
        self.assertIn("boom", said)

    def test_an_interface_of_another_version_is_refused(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "update mnml-agent and mnml-agent-ui"):
            self.run_with(f"send(type='ready', version={protocol.VERSION + 1})\nuntil('exit')\n")

    def test_without_an_interface_it_says_how_to_get_one(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch.object(launch, "interface_command", side_effect=ValueError("not installed")),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(1, launch.run_interface(mock.Mock()))
        self.assertEqual("not installed\n", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
