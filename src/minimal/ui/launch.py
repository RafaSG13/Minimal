"""Starts the terminal interface as a child process and serves it (:mod:`minimal.ui.bridge`) until the user quits.

The child inherits the terminal and draws on it; the two talk over a socket whose file descriptor the child gets in
``$MINIMAL_UI_FD``. minimal stays the process the user started, so it can take the terminal back for a command that
needs it (``/login``, an editor).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import termios
from pathlib import Path

from minimal import config
from minimal.core.host import Host
from minimal.ui.bridge import Bridge, Channel
from minimal.ui.protocol import FD_VARIABLE

COMMAND_VARIABLE = "MINIMAL_UI"
"""Environment variable with the path of another interface to run."""

EXIT_TIMEOUT = 3.0
"""Seconds the interface gets to restore the terminal and exit."""


RESTORE = "\x1b[<u\x1b[>4;0m\x1b[?1000;1002;1003;1004;1006;2004;2026l\x1b[?1049l\x1b[0m\x1b[?25h"
"""Undoes what an interface does to a terminal: keyboard and mouse modes, paste marks, the alternate screen, the cursor."""


def _terminal_mode() -> list | None:
    """How the terminal handles input now, to put back with :func:`_restore_terminal`; ``None`` without one."""
    try:
        return termios.tcgetattr(0)
    except termios.error:
        return None


def _restore_terminal(mode: list | None) -> None:
    """Give the user a working terminal after an interface that died without cleaning up."""
    if mode is not None:
        termios.tcsetattr(0, termios.TCSAFLUSH, mode)
        print(RESTORE, end="", flush=True)


def interface_command() -> list[str]:
    """The command line of the interface: ``$MINIMAL_UI``, the installed ``mnml-agent-ui``, or the sources of this checkout.

    Raises:
        ValueError: if there is none.
    """
    if given := os.environ.get(COMMAND_VARIABLE):
        return [given]
    try:
        from mnml_agent_ui import binary  # type: ignore[import-not-found]  # a package of its own, one per platform
    except ImportError:
        pass
    else:
        return [str(binary())]
    sources = Path(__file__).resolve().parents[3] / "ui"
    bun = sources / "node_modules" / ".bin" / "bun"
    if bun.exists():
        return [str(bun), str(sources / "src" / "main.tsx")]
    if (sources / "package.json").exists():
        raise ValueError(f"the interface's packages are not installed: run `npm install` in {sources}")
    raise ValueError("the terminal interface is not installed: reinstall mnml-agent, which brings mnml-agent-ui")


def run_interface(host: Host) -> int:
    """Run the interface until the user quits, and remember the theme picked meanwhile; returns the exit status."""
    try:
        command = interface_command()
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    mode = _terminal_mode()
    ours, theirs = socket.socketpair()
    with tempfile.TemporaryFile() as errors:  # written to the terminal it would garble the screen
        env = {**os.environ, FD_VARIABLE: str(theirs.fileno())}
        child = subprocess.Popen(command, pass_fds=[theirs.fileno()], env=env, stderr=errors)
        theirs.close()
        channel = Channel(ours)
        bridge = Bridge(host, channel)
        started = bridge.theme
        try:
            bridge.run()
        finally:
            channel.close()
            try:
                child.wait(EXIT_TIMEOUT)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        errors.seek(0)
        problem = errors.read().decode(errors="replace").strip()
    if bridge.theme != started:
        try:
            config.update_global({"theme": bridge.theme})
        except (OSError, ValueError) as e:
            print(f"Theme not saved: {e}", file=sys.stderr)
    if bridge.quitting:
        return 0
    _restore_terminal(mode)
    print(f"The interface stopped (exit status {child.returncode}). The session is saved: minimal -c", file=sys.stderr)
    if problem:
        print(problem, file=sys.stderr)
    return 1
