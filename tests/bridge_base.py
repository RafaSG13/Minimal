"""A real App served by the real bridge to a test that stands in for the interface. No tests here: it is a base."""

from __future__ import annotations

import json
import queue
import socket
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from minimal import config
from minimal.core.app import App
from minimal.core.host import Host
from minimal.core import session
from minimal.core.session import Session
from minimal.extensions import loader
from minimal.extensions.registry import Registry
from minimal.providers.base import Reply
from minimal.ui import protocol
from minimal.ui.bridge import Bridge, Channel
from minimal.ui.commands import register_builtin_commands

WAIT = 5.0


def text(value: str) -> dict:
    return {"type": "text", "text": value}


def call(id: str, name: str, **input: Any) -> dict:
    return {"type": "tool_use", "id": id, "name": name, "input": input}


class Scripted:
    """A provider that runs one function per request; each gets ``on_text`` and returns the reply's content."""

    name = "fake"

    def __init__(self, *steps: Callable[[Any], list[dict]]) -> None:
        self.steps = list(steps)
        self.requests: list[list[dict]] = []

    def stream(self, *, messages: list[dict], on_text: Any, **_: Any) -> Reply:
        self.requests.append(json.loads(json.dumps(messages)))
        content = self.steps.pop(0)(on_text)
        uses = any(block["type"] == "tool_use" for block in content)
        return Reply(content=content, stop_reason="tool_use" if uses else "end_turn")


def says(value: str) -> Callable[[Any], list[dict]]:
    def step(on_text: Any) -> list[dict]:
        on_text(value)
        return [text(value)]

    return step


class Interface:
    """The other end of the socket: keeps what arrives and waits for what a test expects."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.seen: list[dict] = []
        self.arrived: queue.SimpleQueue[dict | None] = queue.SimpleQueue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        with self.sock.makefile("r", encoding="utf-8") as lines:
            for line in lines:
                self.arrived.put(json.loads(line))
        self.arrived.put(None)

    def send(self, type: str, **fields: Any) -> None:
        self.sock.sendall(json.dumps({"type": type, **fields}).encode() + b"\n")

    def until(self, type: str, **fields: Any) -> dict:
        """The next message of ``type`` with these fields; the ones before it are kept in :attr:`seen`."""
        deadline = time.monotonic() + WAIT
        while True:
            try:
                message = self.arrived.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError(f"no {type} {fields}; got {[m['type'] for m in self.seen[-15:]]}") from None
            if message is None:
                raise AssertionError(f"closed before {type} {fields}")
            self.seen.append(message)
            if message["type"] == type and all(message.get(k) == v for k, v in fields.items()):
                return message

    def idle(self) -> None:
        self.until("activity", busy=False)

    def run(self, line: str) -> None:
        """Send ``line`` and wait until what it started ends."""
        self.send("submit", text=line)
        self.until("activity", busy=True)
        self.idle()

    def blocks(self) -> list[dict]:
        """The transcript after everything seen so far, as the interface would hold it."""
        shown: dict[int, dict] = {}
        for message in self.seen:
            match message["type"]:
                case "transcript.reset":
                    shown = {b["id"]: dict(b) for b in message["blocks"]}
                case "block.put":
                    shown[message["block"]["id"]] = dict(message["block"])
                case "block.append":
                    shown[message["id"]]["text"] += message["text"]
                case "block.done":
                    shown[message["id"]]["done"] = True
                case "block.drop":
                    del shown[message["id"]]
        return list(shown.values())


class BridgeBase(unittest.TestCase):
    """``start()`` gives the :class:`Interface` of a minimal that runs a :class:`Scripted` provider in temporary folders."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        for target, name, value in (
            (config, "HOME_DIR", self.root / "home"),
            (config, "SETTINGS_FILE", self.root / "home" / "settings.json"),
            (config, "TRUST_FILE", self.root / "home" / "trusted.json"),
            (session, "SESSIONS_DIR", self.root / "home" / "sessions"),
            (loader, "GLOBAL_EXTENSIONS_DIR", self.root / "home" / "extensions"),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def extension(self, source: str) -> None:
        folder = self.root / "home" / "extensions"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "sample.py").write_text(f'"""Sample."""\n__version__ = "1.0"\n__api__ = "3"\n{source}', encoding="utf-8")

    def start(self, *steps: Callable[[Any], list[dict]], approve: bool = True, messages: list[dict] | None = None) -> Interface:
        """A minimal serving an interface that is ready and idle."""
        self.app = App(
            registry=Registry(),
            session=Session("t", self.root / "t.jsonl"),
            cwd=str(self.cwd),
            auto_approve=approve,
            register_commands=register_builtin_commands,
        )
        self.app.messages.extend(messages or [])
        self.app.reload_extensions()
        self.provider = Scripted(*steps)
        self.app.provider_name, self.app.model, self.app.provider = "fake", "fake-1", self.provider
        ours, theirs = socket.socketpair()
        self.bridge = Bridge(Host(self.app), Channel(ours))
        interface = Interface(theirs)
        thread = threading.Thread(target=self.bridge.run, daemon=True)
        thread.start()

        def stop() -> None:
            interface.sock.shutdown(socket.SHUT_RDWR)
            thread.join(WAIT)
            self.assertFalse(thread.is_alive(), "the bridge did not stop")
            ours.close()
            theirs.close()

        self.addCleanup(stop)
        interface.send("ready", version=protocol.VERSION)
        interface.idle()
        return interface
