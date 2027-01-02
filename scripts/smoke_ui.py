"""Use minimal with its real interface in a pseudo-terminal: ``python scripts/smoke_ui.py [path/to/minimal]``.

An extension with a scripted model and a ``ui.tsx`` stands in for the network. It checks that the screen shows the reply,
highlighted code and the component of the ``ui.tsx``, and that ``/exit`` ends with status 0. Exits 1, with what was on
the screen, if anything is missing. Standard library only: CI runs it against the built wheels.
"""

from __future__ import annotations

import fcntl
import os
import pty
import re
import select
import struct
import sys
import tempfile
import termios
import time
from pathlib import Path

EXTENSION = '''"""A scripted model and a panel."""
from minimal.api import ProviderSpec, Reply

__version__ = "1.0"
__api__ = "3"


class Scripted:
    name = "scripted"

    def stream(self, *, on_text, **_):
        text = "It says **hello**.\\n\\n```python\\nprint('from code')\\n```\\n"
        on_text(text)
        return Reply(content=[{"type": "text", "text": text}], stop_reason="end_turn")


def register(minimal):
    minimal.add_provider(
        ProviderSpec(name="scripted", create=lambda *a, **k: Scripted(), default_model="m", env_keys=(), description="x")
    )
    minimal.register_panel("panel", lambda ctx: minimal.component("Panel", {"name": "component"}), title="smoke")
'''
INTERFACE = """import { type Drawn, useColors } from "minimal/ui"

export function Panel({ name, width }: Drawn<{ name: string }>) {
  return <text fg={useColors()("accent")}>{`drawn-${name}-${width > 0}`}</text>
}
"""
ESCAPES = re.compile(r"\x1b(?:\[[0-9;?<>=]*[ -/]*[@-~]|[\]P_][^\x07\x1b]*(?:\x07|\x1b\\)|.)")
ANSWERS = {b"\x1b[6n": b"\x1b[1;1R", b"\x1b[c": b"\x1b[?62c"}
"""What a terminal answers to what an interface asks it at the start."""
TIMEOUT = 20.0


class Terminal:
    """A program in a pseudo-terminal of 120 columns and 40 rows."""

    def __init__(self, argv: list[str], cwd: str, env: dict[str, str]) -> None:
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(cwd)
            os.execvpe(argv[0], argv, env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        self.output = b""

    def read(self, seconds: float) -> bool:
        """Take what it writes for up to ``seconds``; ``False`` once it ended."""
        if not select.select([self.fd], [], [], seconds)[0]:
            return True
        try:
            data = os.read(self.fd, 65536)
        except OSError:
            return False
        for question, answer in ANSWERS.items():
            if asked := data.count(question):
                os.write(self.fd, answer * asked)
        self.output += data
        return bool(data)

    def text(self) -> str:
        """Everything it wrote so far, without the escape sequences."""
        return ESCAPES.sub("", self.output.decode(errors="replace"))

    def wait_for(self, *wanted: str) -> None:
        """Read until all of ``wanted`` was written.

        Raises:
            AssertionError: if it is not within :data:`TIMEOUT` seconds.
        """
        deadline = time.monotonic() + TIMEOUT
        while missing := [text for text in wanted if text not in self.text()]:
            if time.monotonic() > deadline or not self.read(0.2):
                raise AssertionError(f"never showed {missing}; the end of the screen was:\n{self.text()[-2000:]}")

    def wait(self) -> int:
        """Its exit status."""
        deadline = time.monotonic() + TIMEOUT
        while self.read(0.2):
            if time.monotonic() > deadline:
                raise AssertionError("it did not exit")
        return os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])


def main(argv: list[str]) -> int:
    """Run the command line; return the exit status."""
    minimal = os.path.abspath(argv[0]) if argv else "minimal"
    with tempfile.TemporaryDirectory() as tmp:
        home, extension = Path(tmp, "home"), Path(tmp, "smoke")
        home.mkdir()
        extension.mkdir()
        (extension / "__init__.py").write_text(EXTENSION)
        (extension / "ui.tsx").write_text(INTERFACE)
        env = {**os.environ, "HOME": str(home), "TERM": "xterm-256color", "COLORTERM": "truecolor"}
        started = time.monotonic()
        terminal = Terminal([minimal, "--provider", "scripted", "-e", str(extension)], tmp, env)
        try:
            terminal.wait_for("Message,", "smoke", "drawn-component-true")
            print(f"started in {time.monotonic() - started:.2f} s")
            os.write(terminal.fd, b"hi\r")
            terminal.wait_for("hello", "print", "from code")
            os.write(terminal.fd, b"/exit\r")
            status = terminal.wait()
        except AssertionError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    print(f"exit status {status}")
    return 1 if status else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
