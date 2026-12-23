"""The bash tool."""

from __future__ import annotations

from typing import Any

from minimal.extensions.registry import Tool
from minimal.tools import process


def bash(input: dict, ctx: Any) -> str:
    """Run a command with ``/bin/bash -c`` and report stdout, stderr and the exit code.

    On timeout the whole process group is killed, so child processes die too,
    and the result ends with ``[exit 1 (timeout)]``. The same happens, with
    ``[exit 1 (interrupted)]``, when ``ctx.cancelled`` turns true while the command runs.

    The command counts as running until it has exited and closed both pipes
    (a background child that keeps them open runs into the timeout). Only the
    first :data:`~minimal.tools.process.MAX_CAPTURE` bytes of each stream are kept; the agent loop clips
    what the model sees after the ``tool_result`` handlers saw all of it.
    """
    timeout_s = input.get("timeout_ms", 120_000) / 1000
    argv = ["/bin/bash", "-c", input["command"]]
    wrap = getattr(ctx, "_wrap_command", None)
    if wrap:
        argv = wrap(argv)  # a command wrapper (sandbox) rewrites it; if it fails nothing runs
    outcome = process.run(argv, cwd=ctx.cwd, timeout=timeout_s, cancelled=lambda: ctx.cancelled, inherit_stdin=True)
    if outcome.stopped:
        status = f"exit 1 ({outcome.stopped})"
    else:
        status = f"exit {outcome.returncode}"
    out = outcome.stdout
    err = outcome.stderr
    if err:
        out += f"\n[stderr]\n{err}"
    out += f"\n[{status}]"
    return out.strip()


BASH = Tool(
    name="bash",
    description=(
        "Run a shell command in the working directory. Returns stdout, stderr and the exit code. "
        "API keys saved by minimal's setup are not in its environment."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Command to run"},
            "timeout_ms": {"type": "integer", "description": "Maximum time in milliseconds (default 120000)"},
        },
        "required": ["command"],
    },
    run=bash,
    confirm=True,
    subject_key="command",
)
