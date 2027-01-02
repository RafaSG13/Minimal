"""``minimal -p``, run as the real command in a process of its own with a scripted provider from an extension."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

PROVIDER = '''
"""A provider that replays replies.json and writes what it was asked to requests.json."""
__version__ = "1.0"
__api__ = "3"
import json, time
from pathlib import Path
from minimal.api import Reply

HERE = Path(__file__).parent
asked = []

class Scripted:
    name = "scripted"
    def stream(self, **kw):
        asked.append(kw["messages"][-1]["content"])
        (HERE / "requests.json").write_text(json.dumps(asked))
        reply = json.loads((HERE / "replies.json").read_text())[len(asked) - 1]
        if reply == "fail":
            raise ValueError("model is down")
        if reply == "hang":
            for _ in range(200):
                time.sleep(0.05)
                kw["on_text"]("")
        if isinstance(reply, str):
            kw["on_text"](reply)
            return Reply(content=[{"type": "text", "text": reply}], stop_reason="end_turn")
        return Reply(content=[{"type": "tool_use", "id": f"c{len(asked)}", **reply}], stop_reason="tool_use")

def register(minimal):
    print("an extension that prints")
    minimal.register_provider("scripted", Scripted, default_model="m")
    minimal.register_command("later", lambda args, ctx: ctx.queue_user_message("from the command"))

    @minimal.on("turn_end")
    def follow_up(event):
        if (HERE / "follow").exists():
            (HERE / "follow").unlink()
            event["ctx"].queue_user_message("/later")
'''


class HeadlessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.cwd = self.tmp / "work"
        self.cwd.mkdir()
        (self.tmp / "provider.py").write_text(textwrap.dedent(PROVIDER))

    def start(self, *args, replies=(), allow=(), stdin=subprocess.DEVNULL):
        (self.tmp / "replies.json").write_text(json.dumps(list(replies)))
        home = self.tmp / "home/.minimal"
        home.mkdir(parents=True, exist_ok=True)
        (home / "settings.json").write_text(json.dumps({"permissions": {"allow": list(allow)}}))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MINIMAL_", "ANTHROPIC_"))}
        return subprocess.Popen(
            [sys.executable, "-m", "minimal.cli", "--ext", str(self.tmp / "provider.py"), *args],
            cwd=self.cwd, env={**env, "HOME": str(self.tmp / "home")}, text=True,
            stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )  # fmt: skip

    def run_cli(self, *args, input=None, **kwargs):
        """``(exit status, stdout, stderr)`` of ``minimal --provider scripted`` with ``args``."""
        stdin = subprocess.DEVNULL if input is None else subprocess.PIPE
        process = self.start("--provider", "scripted", *args, stdin=stdin, **kwargs)
        out, err = process.communicate(input, timeout=60)
        return process.returncode, out, err

    def asked(self):
        return json.loads((self.tmp / "requests.json").read_text())

    BASH = {"name": "bash", "input": {"command": "echo hi > made.txt"}}

    def test_only_the_answer_goes_to_stdout(self):
        (self.cwd / "a.txt").write_text("x")
        status, out, err = self.run_cli("-p", "hi", replies=[{"name": "read", "input": {"path": "a.txt"}}, "All good."])
        self.assertEqual((status, out), (0, "All good.\n"), err)
        self.assertIn("read", err)

    def test_a_call_that_would_ask_is_refused_and_the_model_is_told_which_rule_allows_it(self):
        status, out, err = self.run_cli("-p", "hi", replies=[self.BASH, "Could not."])
        self.assertEqual((status, out), (0, "Could not.\n"), err)
        self.assertFalse((self.cwd / "made.txt").exists())
        result = self.asked()[1][0]
        self.assertTrue(result["is_error"])
        self.assertIn("without a user who could approve it", result["content"])
        self.assertIn("denied: Allow bash", err)

    def test_an_allow_rule_lets_the_call_run(self):
        write = {"name": "write", "input": {"path": "made.txt", "content": "hi"}}
        status, _, err = self.run_cli("-p", "hi", replies=[write, "Done."], allow=["write(made.txt)"])
        self.assertEqual((status, (self.cwd / "made.txt").read_text()), (0, "hi"), err)
        self.assertNotIn("denied", err)

    def test_json_reports_the_result_what_was_denied_and_the_usage(self):
        status, out, _ = self.run_cli("-p", "hi", "--output", "json", replies=[self.BASH, "ñ"])
        report = json.loads(out)
        self.assertEqual((status, report["status"], report["result"], report["error"]), (0, "done", "ñ", None))
        self.assertEqual(report["denied"], ["Allow bash: echo hi > made.txt?"])
        self.assertEqual((report["provider"], report["model"], report["usage"]["requests"]), ("scripted", "m", 2))
        self.assertTrue((self.tmp / f"home/.minimal/sessions/{report['session_id']}.jsonl").exists())

    def test_a_failed_turn_exits_with_1_and_prints_no_answer(self):
        status, out, err = self.run_cli("-p", "hi", replies=["fail"])
        self.assertEqual((status, out), (1, ""))
        self.assertIn("model is down", err)
        status, out, _ = self.run_cli("-p", "hi", "--output", "json", replies=["fail"])
        self.assertEqual((status, json.loads(out)["status"], json.loads(out)["error"]), (1, "error", "model is down"))

    def test_piped_text_follows_the_prompt_and_its_mentions_are_not_expanded(self):
        (self.cwd / "a.txt").write_text("CONTENT")
        self.run_cli("-p", "review", input="+ see @a.txt", replies=["ok"])
        self.assertEqual(self.asked(), ["review\n\n+ see @a.txt"])
        self.run_cli("-p", input="only this", replies=["ok"])
        self.assertEqual(self.asked(), ["only this"])
        self.run_cli("-p", "see @a.txt", replies=["ok"])
        self.assertIn("CONTENT", self.asked()[0])

    def test_messages_extensions_queue_are_sent_too_and_the_last_answer_wins(self):
        (self.tmp / "follow").touch()
        status, out, err = self.run_cli("-p", "hi", replies=["one", "two"])
        self.assertEqual((status, out), (0, "two\n"), err)
        self.assertEqual(self.asked(), ["hi", "from the command"])

    def test_a_session_can_go_on(self):
        _, out, _ = self.run_cli("-p", "one", "--output", "json", replies=["1"])
        _, again, _ = self.run_cli("-c", "-p", "two", "--output", "json", replies=["2"])
        self.assertEqual(json.loads(out)["session_id"], json.loads(again)["session_id"])

    def test_wrong_usage_exits_with_2_before_anything_runs(self):
        for args, message in (
            (("-p",), "needs a prompt"),
            (("-p", "hi", "-y"), "permissions.allow"),
            (("--output", "json"), "--output needs -p"),
            (("-p", "hi", "--setup"), "--setup needs the terminal"),
            ((), "minimal -p"),
        ):
            with self.subTest(args=args):
                status, out, err = self.run_cli(*args, replies=["never"])
                self.assertEqual((status, out), (2, ""))
                self.assertIn(message, err)
        self.assertFalse((self.tmp / "requests.json").exists())

    def test_without_a_provider_it_fails_instead_of_starting_setup(self):
        process = self.start("-p", "hi")
        out, err = process.communicate(timeout=60)
        self.assertEqual((process.returncode, out), (1, ""))
        self.assertIn("minimal --setup", err)

    def test_ctrl_c_exits_with_130_and_keeps_the_session_valid(self):
        process = self.start("--provider", "scripted", "-p", "hi", replies=["hang"])
        deadline = time.monotonic() + 30
        while not (self.tmp / "requests.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        process.send_signal(signal.SIGINT)
        out, err = process.communicate(timeout=30)
        self.assertEqual((process.returncode, out), (130, ""), err)


if __name__ == "__main__":
    unittest.main()
