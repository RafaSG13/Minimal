"""The prompt as the core serves it: completions, history, queued messages, mentioned files, pasted pictures and the
notification of a turn's end; and the ``/copy`` and ``/export`` commands."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from minimal import config
from minimal.core import mentions
from minimal.core.app import App, ConsoleFrontend
from minimal.core.history import PromptHistory, history_path
from minimal.core.session import Session
from minimal.extensions.registry import Registry
from minimal.providers.base import image_block
from minimal.ui import commands, completion, paste
from minimal.ui.commands import register_builtin_commands
from minimal.ui.export import session_markdown

from tests.bridge_base import WAIT, BridgeBase, Interface, call, says, text

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20


class PromptBase(BridgeBase):
    def settings(self, **ui) -> None:
        """Write the global settings file with these ``ui.*`` values."""
        config.SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.SETTINGS_FILE.write_text(json.dumps({"ui": ui}))

    @staticmethod
    def users(ui: Interface) -> list[dict]:
        return [b for b in ui.blocks() if b["kind"] == "user"]


class HistoryTest(PromptBase):
    def test_history_is_saved_per_project_privately_capped_and_sent_to_the_next_run(self) -> None:
        self.settings(history_size=2)
        ui = self.start(says("1"), says("2"), says("3"))
        for line in ("one", "two", "three", "/tools", "/tools"):  # a repeated entry is kept once
            ui.run(line)
        self.assertEqual(["three", "/tools"], [m for m in ui.seen if m["type"] == "history"][-1]["entries"])
        path = history_path(str(self.cwd))
        self.assertEqual(self.root / "home" / "data" / "projects", path.parent.parent)
        self.assertEqual({"entries": ["three", "/tools"]}, json.loads(path.read_text()))
        self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertEqual(0o700, path.parent.stat().st_mode & 0o777)
        again = self.start()
        self.assertEqual(["three", "/tools"], next(m for m in again.seen if m["type"] == "history")["entries"])

    def test_history_keeps_entries_other_processes_saved_and_ignores_a_corrupt_file(self) -> None:
        path = self.root / "history.json"
        path.write_text("not json")
        first = PromptHistory(path)
        self.assertEqual([], first.entries)
        other = PromptHistory(path)
        first.add("a")
        other.add("b")
        self.assertEqual(["a", "b"], PromptHistory(path).entries)
        self.assertEqual([], PromptHistory(path, 0).entries)

    def test_a_history_that_cannot_be_saved_warns_once_and_still_recalls(self) -> None:
        ui = self.start()
        with mock.patch.object(config, "write_private", side_effect=OSError("disk full")):
            ui.run("/tools")
            ui.run("/help")
        self.assertEqual(1, sum("disk full" in m["text"] for m in ui.seen if m["type"] == "notice"))
        self.assertEqual(["/tools", "/help"], [m for m in ui.seen if m["type"] == "history"][-1]["entries"])


class QueueTest(PromptBase):
    def test_a_message_sent_while_tools_run_reaches_the_model_with_their_results(self) -> None:
        (self.cwd / "a.txt").write_text("CONTENT")
        running, go_on = threading.Event(), threading.Event()
        self.addCleanup(go_on.set)

        def slow(input, ctx) -> str:
            running.set()
            go_on.wait(WAIT)
            return "done"

        ui = self.start(lambda _: [call("c", "slow")], says("As you say."))
        self.app.registry.register_tool("slow", slow)
        ui.send("submit", text="q")
        self.assertTrue(running.wait(WAIT))
        ui.send("submit", text="use @a.txt\nplease")
        ui.until("activity", queued=["use @a.txt\nplease"])
        go_on.set()
        ui.until("activity", queued=[], busy=True)  # it no longer waits, and the turn goes on
        ui.idle()
        self.assertEqual(2, len(self.provider.requests))
        result, said = self.provider.requests[1][-1]["content"]
        self.assertEqual(("tool_result", "done"), (result["type"], result["content"]))
        self.assertIn("CONTENT", said["text"])
        first, second = self.users(ui)
        self.assertEqual(("q", False), (first["text"], first["steered"]))
        self.assertEqual(("use @a.txt\nplease", True), (second["text"], second["steered"]))
        self.assertEqual(["attached a.txt (7 characters)"], second["notes"])
        again = self.start(messages=self.app.messages)
        self.assertEqual(["q", "use @a.txt\nplease"], [b["text"] for b in self.users(again)])

    def test_messages_no_tool_result_carried_are_sent_one_by_one_when_the_turn_ends(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)

        def first(on_text) -> list[dict]:
            release.wait(WAIT)
            return says("first")(on_text)

        ui = self.start(first, says("second"), says("third"))
        for line in ("one", "two", "three"):
            ui.send("submit", text=line)
        ui.until("activity", queued=["two", "three"])
        release.set()
        ui.until("activity", queued=["three"], busy=True)
        ui.idle()
        self.assertEqual(["one", "two", "three"], [m["content"] for m in self.app.messages if m["role"] == "user"])
        shown = [b["text"] for b in ui.blocks() if b["kind"] in ("user", "text")]
        self.assertEqual(["one", "first", "two", "second", "three", "third"], shown)


class MentionTest(PromptBase):
    def test_a_mentioned_file_goes_with_the_message_and_the_transcript_shows_what_was_typed(self) -> None:
        (self.cwd / "a.txt").write_text("secret contents")
        ui = self.start(says("ok"))
        ui.run("read @a.txt")
        self.assertEqual(
            'read @a.txt\n\n<file path="a.txt">\nsecret contents\n</file>', self.provider.requests[0][0]["content"]
        )
        (user,) = self.users(ui)
        self.assertEqual(("read @a.txt", ["attached a.txt (15 characters)"]), (user["text"], user["notes"]))
        (user,) = self.users(self.start(messages=self.app.messages))  # resumed
        self.assertEqual(("read @a.txt", ["attached a.txt"]), (user["text"], user["notes"]))

    def test_files_outside_the_working_directory_binary_files_and_links_out_are_never_attached(self) -> None:
        (self.cwd / "blob.bin").write_bytes(b"\x00\x01\x02")
        (self.root / "secret.txt").write_text("top secret")
        (self.cwd / "link.txt").symlink_to(self.root / "secret.txt")
        line = "see @../secret.txt @link.txt @blob.bin @/etc/hosts @nothing"
        ui = self.start(says("ok"))
        ui.run(line)
        self.assertEqual(line, self.provider.requests[0][0]["content"])  # nothing appended
        self.assertEqual(
            [
                "@../secret.txt: outside the working directory, not attached",
                "@link.txt: outside the working directory, not attached",
                "@blob.bin: binary file, not attached",
                "@/etc/hosts: outside the working directory, not attached",
            ],
            self.users(ui)[0]["notes"],
        )

    def test_a_long_file_is_cut_at_the_setting(self) -> None:
        (self.cwd / "big.txt").write_text("x" * 100)
        self.settings(mention_max_chars=10)
        ui = self.start(says("ok"))
        ui.run("@big.txt")
        self.assertEqual(
            '@big.txt\n\n<file path="big.txt">\n' + "x" * 10 + "\n[truncated to the first 10 characters]\n</file>",
            self.provider.requests[0][0]["content"],
        )

    def test_files_respect_gitignore_in_a_repository_and_a_walk_skips_dependency_folders_elsewhere(self):
        mentions._cache.clear()
        (self.cwd / "keep.py").write_text("")
        (self.cwd / "skip.log").write_text("")
        (self.cwd / ".gitignore").write_text("*.log\n")
        (self.cwd / "node_modules").mkdir()
        (self.cwd / "node_modules" / "dep.js").write_text("")
        if shutil.which("git"):
            subprocess.run(["git", "init", "-q"], cwd=self.cwd, check=True)
            files = mentions.project_files(str(self.cwd))
            self.assertIn("keep.py", files)
            self.assertNotIn("skip.log", files)
        mentions._cache.clear()
        with mock.patch.object(mentions, "_git_files", return_value=None):
            walked = mentions.project_files(str(self.cwd))
        self.assertIn("keep.py", walked)
        self.assertIn("skip.log", walked)
        self.assertNotIn("node_modules/dep.js", walked)
        mentions._cache.clear()

    def test_matching_ranks_prefixes_before_substrings_before_subsequences_and_caps_results(self):
        files = ["docs/readme.md", "README.md", "src/rd_me.py", "src/app.py", "notes.txt"]
        self.assertEqual(mentions.match_files("read", files), ["README.md", "docs/readme.md"])
        self.assertEqual(mentions.match_files("rdm", files), ["README.md", "src/rd_me.py", "docs/readme.md"])
        self.assertEqual(len(mentions.match_files("", [f"f{i}" for i in range(100)], limit=5)), 5)

    def test_mentions_ignore_trailing_punctuation_duplicates_and_prose_at_signs(self):
        (self.cwd / "a.txt").write_text("A")
        result = mentions.expand_mentions("see @a.txt, then @a.txt. mail me@a.txt or @nobody", str(self.cwd))
        self.assertEqual([a[0] for a in result.attached], ["a.txt"])
        self.assertEqual(result.notices, [])


class PictureTest(PromptBase):
    def test_a_mentioned_picture_is_attached_and_a_huge_or_outside_one_is_not(self):
        (self.cwd / "shot.png").write_bytes(PNG)
        (self.root / "secret.png").write_bytes(PNG)
        found = mentions.expand_mentions("see @shot.png and @../secret.png", str(self.cwd))
        self.assertEqual(found.content(), [{"type": "text", "text": found.text}, image_block(PNG, "image/png")])
        self.assertEqual(found.text, "see @shot.png and @../secret.png")
        self.assertIn("outside the working directory", found.notices[0])
        with mock.patch.object(mentions, "IMAGE_MAX_BYTES", 10):
            found = mentions.expand_mentions("see @shot.png", str(self.cwd))
        self.assertEqual(found.images, [])
        self.assertIn("picture over", found.notices[0])

    def test_a_dropped_file_is_recognised_however_the_terminal_writes_its_path(self):
        file = self.root / "my shot.png"
        file.write_bytes(PNG)
        escaped = str(file).replace(" ", "\\ ")
        for pasted in (escaped, f"'{file}'", f'"{file}"\n', "file://" + str(file).replace(" ", "%20")):
            self.assertEqual(paste.dropped_picture(pasted), PNG, pasted)
        (self.root / "notes.txt").write_text("hello")
        others = (str(self.root / "notes.txt"), str(self.root / "gone.png"), f"{escaped} {escaped}")
        for pasted in ("shot.png", "/a 'b", "hi", *others):
            self.assertIsNone(paste.dropped_picture(pasted), pasted)

    def test_the_clipboard_is_read_with_the_tool_there_is(self):
        folder = self.root / "bin"
        folder.mkdir()
        for name, output in (
            ("osascript", f"printf '\\302\\253data PNGf{PNG.hex().upper()}\\302\\273\\n'"),
            ("wl-paste", "cat " + str(self.root / "clip.png")),
        ):
            (self.root / "clip.png").write_bytes(PNG)
            tool = folder / name
            tool.write_text(f"#!/bin/sh\n{output}\n")
            tool.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{folder}:/bin:/usr/bin"}), mock.patch.object(
                paste.shutil, "which", lambda program, name=name: program if program == name else None
            ):
                self.assertEqual(paste.clipboard_picture(), PNG, name)
            tool.unlink()
        with mock.patch.object(paste.shutil, "which", return_value=None):
            self.assertIsNone(paste.clipboard_picture())

    def test_a_pasted_picture_is_a_mark_in_the_prompt_and_an_image_in_the_message(self) -> None:
        file = self.root / "dot.png"
        file.write_bytes(PNG)
        ui = self.start(says("a red dot"))
        ui.send("paste", text=str(file))  # dropped on the terminal
        self.assertEqual("[image 1] ", ui.until("draft", how="insert")["text"])
        with mock.patch("minimal.ui.bridge.clipboard_picture", side_effect=[PNG + b"2", PNG + b"3"]):
            for number in (2, 3):
                ui.send("paste", text=None)
                self.assertEqual(f"[image {number}] ", ui.until("draft")["text"])
        ui.run("look [image 1] [image 3]")  # the mark of the second was deleted
        self.assertEqual(
            [text("look [image 1] [image 3]"), image_block(PNG, "image/png"), image_block(PNG + b"3", "image/png")],
            self.provider.requests[0][0]["content"],
        )
        (user,) = self.users(ui)
        self.assertEqual("look [image 1] [image 3]", user["text"])
        notes = ["attached image 1 [image: image/png, 28 bytes]", "attached image 3 [image: image/png, 29 bytes]"]
        self.assertEqual(notes, user["notes"])
        (user,) = self.users(self.start(messages=self.app.messages))  # resumed
        self.assertEqual("look [image 1] [image 3]", user["text"])
        self.assertEqual([f"attached [image: image/png, {size} bytes]" for size in (28, 29)], user["notes"])

    def test_a_pasted_path_that_is_no_picture_comes_back_as_text_and_a_huge_picture_is_refused(self) -> None:
        ui = self.start()
        ui.send("paste", text="/etc/hosts and more")
        self.assertEqual("/etc/hosts and more", ui.until("draft", how="insert")["text"])
        with mock.patch("minimal.ui.bridge.clipboard_picture", return_value=PNG), mock.patch(
            "minimal.core.app.IMAGE_MAX_BYTES", 10
        ):
            ui.send("paste", text=None)
            self.assertIn("Picture not attached", ui.until("notice", kind="warning")["text"])


class CompletionTest(PromptBase):
    def test_a_slash_lists_the_commands_with_descriptions_and_an_exact_name_needs_no_menu(self) -> None:
        self.start()
        self.app.registry.register_command("zeta", lambda args, ctx: None, "the last one")

        def complete(line: str) -> completion.Completion:
            return completion.complete(self.bridge.host, line, len(line), lambda name, e: self.fail(str(e)))

        found = complete("/")
        self.assertEqual(sorted(found.items), found.items)
        self.assertEqual("the last one", found.notes[found.items.index("/zeta")])
        self.assertIn("/help", found.items)
        self.assertEqual(["/zeta"], complete("/ze").items)
        for line in ("/zeta", "/nothing", "plain", "/ze\nta"):
            self.assertEqual(completion.Completion(), complete(line), line)

    def test_built_in_commands_complete_their_arguments(self) -> None:
        ui = self.start()
        self.app.registry.register_mode("plan", description="read only")
        self.app.registry.register_mode("build", description="all")
        offered = {"/mode p": ["plan"], "/ext s": ["search", "settings"], "/theme m": ["minimal"]}
        for number, (line, items) in enumerate(offered.items()):
            ui.send("complete", id=number, text=line, cursor=len(line))
            self.assertEqual(items, ui.until("completions", id=number)["items"], line)

    def test_a_failing_completion_is_reported_once_and_the_next_ones_still_come(self) -> None:
        def boom(args, ctx) -> list[str]:
            raise RuntimeError("broken")

        ui = self.start()
        self.app.registry.register_command("boom", lambda args, ctx: None, complete=boom)
        for number in (1, 2):
            ui.send("complete", id=number, text="/boom x", cursor=7)
            self.assertEqual([], ui.until("completions", id=number)["items"])
        ui.send("complete", id=3, text="/rel", cursor=4)
        self.assertEqual(["/reload"], ui.until("completions", id=3)["items"])
        errors = [b["text"] for b in ui.blocks() if b["kind"] == "error"]
        self.assertEqual(["[extension] /boom completion: broken"], errors)

    def test_extensions_complete_their_commands_and_a_bad_return_is_an_error(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    names = ('alice', 'alan', 'bob')\n"
            "    @minimal.command(complete=lambda args, ctx: [n for n in names if n.startswith(args)])\n"
            "    def greet(args, ctx):\n"
            "        'Say hi.'\n"
            "    minimal.register_command('bad', lambda a, c: None, complete=lambda a, c: 'x')\n"
            "    minimal.register_command('where', lambda a, c: print(minimal.data_dir()))\n"
        )
        ui = self.start()
        host = self.bridge.host
        self.assertEqual(["alice", "alan"], host.complete_args("/greet a"))
        self.assertEqual([], host.complete_args("/greet"))  # still typing the name
        self.assertEqual([], host.complete_args("/help x"))  # no completion function
        with self.assertRaisesRegex(ValueError, "list of strings"):
            host.complete_args("/bad ")
        with self.assertRaises(ValueError):
            self.app.registry.register_command("worse", lambda a, c: None, complete="nope")  # type: ignore[arg-type]
        ui.run("/where")  # the prompt history sits next to the extensions' project data folders
        self.assertEqual(history_path(str(self.cwd)).parent, Path(ui.blocks()[-1]["text"].strip()).parent)


class NotifyTest(PromptBase):
    def rung(self, *, line: str = "hi", focus: bool | None = None, asks: bool = False, **settings) -> list[str]:
        """What is written to the terminal while ``line`` runs; ``focus`` is what the terminal reported before, and
        ``asks`` has the model call a tool that needs permission."""
        self.settings(**settings)
        write = call("t", "write", path="o.txt", content="x")
        ui = self.start(*([lambda _: [write]] if asks else []), says("done"), approve=False)
        self.app.registry.register_command("ask", lambda args, ctx: str(ctx.ui.ask("ok?")))
        if focus is not None:
            ui.send("focus", focused=focus)
        ui.send("submit", text=line)
        if asks or line == "/ask":
            ui.send("dialog.answer", id=ui.until("dialog.open")["id"], value=None)
        ui.idle()
        return [m["data"] for m in ui.seen if m["type"] == "terminal.write"]

    def test_the_end_of_a_long_turn_notifies_unless_the_terminal_has_the_focus(self) -> None:
        (osc,) = self.rung(notify="osc9", notify_after=0)
        self.assertRegex(osc, r"^\x1b\]9;minimal: finished after \d+s\x07$")
        self.assertEqual(["\a"], self.rung(notify="bell", notify_after=0, focus=False))
        self.assertEqual([], self.rung(notify="bell", notify_after=0, focus=True))
        self.assertEqual([], self.rung(notify="bell"))  # shorter than the default 10 s
        self.assertEqual([], self.rung(notify_after=0))  # off by default
        self.assertEqual([], self.rung(notify="bell", notify_after=0, line="/tools"))  # not a turn

    def test_a_dialog_that_waits_during_a_turn_notifies_whatever_its_length(self) -> None:
        self.assertEqual(["\a"], self.rung(asks=True, notify="bell"))
        osc = self.rung(asks=True, notify="osc9", focus=False)
        self.assertEqual(["\x1b]9;minimal: waiting for your answer\x07"], osc)
        self.assertEqual([], self.rung(asks=True, notify="bell", focus=True))
        self.assertEqual([], self.rung(asks=True))
        self.assertEqual([], self.rung(line="/ask", notify="bell"))  # the user is there: it is their command


class PromptSettingsTest(PromptBase):
    def test_invalid_settings_of_the_prompt_are_dropped_with_an_error_and_the_rest_apply(self) -> None:
        self.settings(notify="loud", history_size=-1, composer_max_lines=4)
        layers, errors = config.read_layers(str(self.cwd))
        self.assertEqual({"ui.composer_max_lines": 4}, layers[0].data)
        self.assertEqual(2, len(errors))
        ui = self.start()
        self.assertEqual(4, next(m for m in ui.seen if m["type"] == "layout")["composer_lines"])


class FakeFrontend:
    """A console that also copies to a clipboard, like the terminal UI's frontend."""

    def __init__(self):
        self.copied = []

    def copy_text(self, text):
        self.copied.append(text)
        return True


class CopyExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.cwd = self.tmp / "work"
        self.cwd.mkdir()
        self.core = App(
            registry=Registry(),
            session=Session("sess", self.tmp / "sess.jsonl"),
            cwd=str(self.cwd),
            auto_approve=False,
            register_commands=register_builtin_commands,
        )
        self.core.frontend = FakeFrontend()
        self.core.messages.extend(
            [
                {"role": "user", "content": "first question"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "first answer"},
                        {"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "x" * 500}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t1", "content": "y" * 2000, "is_error": True},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}},
                    ],
                },
                {"role": "assistant", "content": [{"type": "text", "text": "second answer"}]},
                {"role": "user", "content": "follow-up\n\n<file path=\"a.py\">\nprint(1)\n</file>"},
                {"role": "assistant", "content": [{"type": "thinking", "thinking": "hmm"}, text("last")]},
            ]
        )

    def run_command(self, line):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.core.run_command(line)
        return out.getvalue(), err.getvalue()

    def test_copy_sends_the_last_assistant_text_or_the_nth_from_the_end(self):
        with mock.patch.object(commands, "native_copy", return_value="pbcopy"):
            out, _ = self.run_command("/copy")
            self.assertIn("Copied 4 characters of the last reply (OSC 52 + pbcopy).", out)
            out, _ = self.run_command("/copy 3")
            self.assertIn("reply 3 from the end", out)
        self.assertEqual(self.core.frontend.copied, ["last", "first answer"])

    def test_copy_reports_what_it_could_not_do(self):
        self.core.frontend = FakeFrontend()
        with mock.patch.object(commands, "native_copy", return_value=None):
            self.assertIn("(OSC 52)", self.run_command("/copy")[0])
            self.assertIn("usage: /copy [n]", self.run_command("/copy x")[1])
            self.assertIn("there are 3", self.run_command("/copy 9")[1])
        self.core.frontend = ConsoleFrontend()  # no clipboard access of its own
        with mock.patch.object(commands, "native_copy", return_value=None):
            self.assertIn("no clipboard available", self.run_command("/copy")[1])
        self.core.messages.clear()
        self.assertIn("no assistant message to copy", self.run_command("/copy")[1])

    def test_export_writes_markdown_and_refuses_to_overwrite_without_force(self):
        out, _ = self.run_command("/export")
        path = self.cwd / "minimal-session-sess.md"
        self.assertIn(f"Exported 6 messages to {path}", out)
        text = path.read_text()
        self.assertIn("# minimal session", text)
        self.assertIn("- Session: `sess`", text)
        self.assertIn("## You\n\nfirst question", text)
        self.assertIn("**Tool call** `bash`", text)
        self.assertIn("**Tool error** `bash`:", text)
        self.assertIn("… [1200 more characters]", text)  # the 2000-character result is cut to 800
        self.assertIn("… [215 more characters]", text)  # and the 515-character input to 300
        self.assertIn("*[image]*", text)
        self.assertIn("*[thinking omitted]*", text)
        self.assertIn("follow-up\n\n*Attached: `a.py`*", text)
        self.assertNotIn("print(1)", text)
        self.assertEqual(text.count("## Assistant"), 2)  # a tool round trip stays under one heading
        _, err = self.run_command("/export")
        self.assertIn("already exists", err)
        path.write_text("keep")
        self.run_command("/export")
        self.assertEqual(path.read_text(), "keep")
        self.run_command("/export --force")
        self.assertIn("# minimal session", path.read_text())

    def test_export_takes_a_path_and_names_a_title(self):
        self.core.session.title = "Refactor"
        self.run_command("/export notes.md")
        self.assertTrue((self.cwd / "notes.md").read_text().startswith("# Refactor\n"))
        _, err = self.run_command("/export a b")
        self.assertIn("usage: /export [path] [--force]", err)
        _, err = self.run_command("/export missing/dir/x.md")
        self.assertIn("cannot write", err)

    def test_markdown_fences_grow_around_backticks_in_results(self):
        messages = [
            {"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": "read", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "```py\nx\n```"}]},
        ]
        self.assertIn("````text\n```py\nx\n```\n````", session_markdown(messages, "s"))


if __name__ == "__main__":
    unittest.main()
