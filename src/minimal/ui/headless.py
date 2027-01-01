"""``minimal -p``: one prompt, no interface, for scripts and CI.

Nobody can answer a question here, so what would ask is refused: a tool runs if it never asks or if a rule of
``permissions.allow`` covers the call. The model gets the reason and the rule that would allow it.

Only the answer goes to stdout (or, with ``--output json``, one JSON object); the tool calls, the notices and whatever an
extension prints go to stderr.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import stat
import sys
from typing import Any, TextIO

from minimal.core.app import App, ConsoleFrontend, ExitRepl, _visible
from minimal.core.host import Host
from minimal.core.session import has_tool_results
from minimal.providers.base import result_text

EXIT_FAILED = 1
"""Exit status when the turn ended with an error, whatever it was."""


class HeadlessFrontend(ConsoleFrontend):
    """Shows the progress on stderr and refuses every question.

    Attributes:
        error: Why the last turn failed; ``None`` if it did not.
        denied: The questions a tool call was refused for, in order.
    """

    def __init__(self) -> None:
        self.error: str | None = None
        self.denied: list[str] = []

    def text(self, chunk: str) -> None:
        """Nothing: the answer is printed when it is complete."""

    def turn_end(self, error: str | None) -> None:
        self.error = error

    def permission(self, question: str, rule: str | None, saved_in: str | None) -> str:
        """Refuse the call.

        Raises:
            PermissionError: always; its message is the error the model gets.
        """
        self.denied.append(question)
        hint = f"; the rule {rule} in permissions.allow would allow it" if rule else ""
        print(f"denied: {_visible(question)}{_visible(hint)}", file=sys.stderr, flush=True)
        raise PermissionError(
            f"not allowed: minimal runs without a user who could approve it{hint}. Do not retry it: do what you can "
            "without it and say what is missing."
        )

    def ask(self, question: str, timeout: float | None = None) -> bool:
        print(f"no one to ask, taken as no: {_visible(question)}", file=sys.stderr, flush=True)
        return False

    def choose(self, title: str, options: list[tuple[str, str]], timeout: float | None = None) -> str | None:
        self.ask(title)
        return None

    def choose_many(
        self, title: str, options: list[tuple[str, str, bool]], timeout: float | None = None
    ) -> list[str] | None:
        self.ask(title)
        return None

    def ask_text(self, title: str, timeout: float | None = None) -> str | None:
        self.ask(title)
        return None


def piped_input() -> str:
    """What another program or a file sends on stdin; ``""`` if stdin is anything else (a terminal, ``/dev/null``).

    Raises:
        ValueError: if it is not UTF-8 text.
    """
    try:
        mode = os.fstat(sys.stdin.fileno()).st_mode
    except (AttributeError, OSError, ValueError):  # no stdin
        return ""
    if not (stat.S_ISFIFO(mode) or stat.S_ISREG(mode)):
        return ""
    try:
        return sys.stdin.buffer.read().decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("stdin is not UTF-8 text") from None


def answer(messages: list[dict]) -> str:
    """The text of the last reply if it ends ``messages``; ``""`` if the turn ended before one."""
    if not messages or messages[-1]["role"] != "assistant" or has_tool_results(messages[-1]):
        return ""
    return result_text(messages[-1]["content"])


def run_headless(app: App, prompt: str, piped: str, output: str, stdout: TextIO) -> int:
    """Run ``prompt`` (with the files it mentions, then ``piped``) as one turn, and the messages extensions queue after
    it; print the answer to ``stdout`` and return the exit status. The caller has pointed ``sys.stdout`` elsewhere, so
    that what extensions print does not end up in the answer."""
    frontend = HeadlessFrontend()
    app.frontend = frontend
    host = Host(app)
    for problem in (*host.extension_errors, *host.extension_problems, host.untrusted_notice()):
        if problem:
            print(f"warning: {_visible(problem)}", file=sys.stderr)
    host.begin()
    message = host.expand(prompt)
    for notice in message.notices:
        print(f"warning: {_visible(notice)}", file=sys.stderr)
    if piped.strip():  # not expanded: an @ in a diff or a log is not a mention
        message.text = f"{message.text}\n\n{piped}" if message.text else piped
    host.submit(message)
    while frontend.error is None and (queued := host.next_queued()) is not None:
        if queued.startswith("/"):
            with contextlib.suppress(ExitRepl):
                host.run_command(queued)
        else:
            host.submit(host.expand(queued))
    failed = frontend.error is not None
    text = "" if failed else answer(app.messages)
    if output == "json":
        print(json.dumps(_report(app, frontend, text), ensure_ascii=False), file=stdout, flush=True)
    elif not failed:
        print(text, file=stdout, flush=True)
    if failed:
        print(f"Error: {_visible(frontend.error or '')}", file=sys.stderr)
    return EXIT_FAILED if failed else 0


def _report(app: App, frontend: HeadlessFrontend, text: str) -> dict[str, Any]:
    """What ``--output json`` prints."""
    totals = app.usage.totals
    return {
        "status": "error" if frontend.error is not None else "done",
        "result": text,
        "error": frontend.error,
        "denied": frontend.denied,
        "session_id": app.session.id,
        "provider": app.provider_name,
        "model": app.model,
        "usage": {f.name: getattr(totals, f.name) for f in dataclasses.fields(totals) if f.name != "by_model"},
    }
