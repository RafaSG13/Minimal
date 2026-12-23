"""Run a child process with a deadline, cancellation and capped output: shared by ``bash`` and ``ctx.run_process``."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from minimal import config


def command_env() -> dict[str, str]:
    """The environment for commands: ours without the API keys saved by setup (``~/.minimal/keys.json``).

    Those keys are for the providers; a command the model runs has no use for
    them and could send them anywhere. Excluded are the names listed in the
    file now plus every name this process ever copied into ``os.environ``, so
    deleting or rewriting the file mid-session does not expose them. Variables
    exported in the shell under other names are kept.

    Raises:
        ValueError: if the key store exists but cannot be read: the keys can't
            be told apart from other variables, so no command runs.
    """
    saved = config.injected_key_names() | config.load_keys().keys()
    return {k: v for k, v in os.environ.items() if k not in saved}


MAX_CAPTURE = 1_000_000
"""Bytes of each of a command's streams kept by :func:`run`; the rest is read and discarded."""


def drain(pipe: Any, chunks: list[bytes]) -> None:
    """Read ``pipe`` to EOF, keeping its first :data:`MAX_CAPTURE` bytes in ``chunks``."""
    kept = 0
    with pipe:
        # read1 returns whatever is available: data must not sit in the buffer while a child keeps the pipe open
        for chunk in iter(lambda: pipe.read1(65536), b""):
            if kept < MAX_CAPTURE:
                chunk = chunk[: MAX_CAPTURE - kept]
                chunks.append(chunk)
                kept += len(chunk)


def decode_output(chunks: list[bytes]) -> str:
    """The captured bytes as text: UTF-8 (bad bytes replaced), ``\\r\\n`` and ``\\r`` mapped to ``\\n``."""
    return b"".join(chunks).decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


@dataclass(frozen=True)
class ProcessResult:
    """What ``ctx.run_process`` returns. API 2.6.

    Attributes:
        returncode: The exit code of the program (negative for a signal).
        stdout: Its standard output, at most 1,000,000 bytes, decoded as UTF-8.
        stderr: Its standard error, with the same limits.
    """

    returncode: int
    stdout: str
    stderr: str


class Outcome(NamedTuple):
    """The result of :func:`run`: ``stopped`` is ``None``, ``"timeout"`` or ``"interrupted"``."""

    returncode: int
    stdout: str
    stderr: str
    stopped: str | None


def _feed(pipe: Any, data: bytes) -> None:
    """Write ``data`` to a child's stdin and close it; a child that exits without reading is not an error."""
    try:
        pipe.write(data)
        pipe.close()
    except OSError:
        pass


def run(
    argv: list[str],
    *,
    cwd: str,
    timeout: float,
    cancelled: Callable[[], bool],
    input: bytes | None = None,
    inherit_stdin: bool = False,
    env: Mapping[str, str] | None = None,
) -> Outcome:
    """Run ``argv`` in its own process group and wait for it, its pipes included.

    On the deadline, or when ``cancelled()`` turns true, the whole process group is
    killed and ``stopped`` says why (``returncode`` is then 1). The command counts as
    running until it has exited and closed both pipes (a background child that keeps
    them open runs into the timeout).

    Args:
        argv: Program and arguments, already wrapped by any command wrapper.
        cwd: Working directory.
        timeout: Seconds before the process group is killed.
        cancelled: Polled every 0.2 s; true kills the process group.
        input: Bytes written to the child's stdin, which is then closed.
        inherit_stdin: Give the child our stdin (``bash`` does). Otherwise stdin is ``/dev/null``,
            or a pipe when ``input`` is given.
        env: Variables added to :func:`command_env`.

    Raises:
        ValueError: from :func:`command_env`.
        OSError: if the program cannot be started.
    """
    child_env = command_env()
    if env:
        child_env.update(env)
    stdin: Any = None if inherit_stdin else (subprocess.DEVNULL if input is None else subprocess.PIPE)
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=child_env,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,  # own process group, so a timeout can kill all of it
    )
    stdout: list[bytes] = []
    stderr: list[bytes] = []
    readers = [
        threading.Thread(target=drain, args=(proc.stdout, stdout), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, stderr), daemon=True),
    ]
    if input is not None and not inherit_stdin:
        # a thread: a child that does not read must not keep us from the deadline
        readers.append(threading.Thread(target=_feed, args=(proc.stdin, input), daemon=True))
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + timeout
    while True:
        slice_end = min(time.monotonic() + 0.2, deadline)
        for reader in readers:
            reader.join(max(0.0, slice_end - time.monotonic()))
        try:
            proc.wait(max(0.0, slice_end - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        if proc.returncode is not None and not any(reader.is_alive() for reader in readers):
            return Outcome(proc.returncode, decode_output(stdout), decode_output(stderr), None)
        timed_out = time.monotonic() >= deadline
        if timed_out or cancelled():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            for reader in readers:  # a child that left the group may still hold a pipe: don't wait for it
                reader.join(1)
            return Outcome(1, decode_output(stdout), decode_output(stderr), "timeout" if timed_out else "interrupted")
