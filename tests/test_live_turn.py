"""What a user sees and does while a turn runs: reasoning and tool calls as the model writes them, pictures, messages sent
in the middle of a turn. The Anthropic requests go through the real SDK to a fake transport."""

import copy
import json
import os
import threading
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import anthropic
import httpx2
from textual import events
from textual.widgets import Markdown

from minimal.core import mentions
from minimal.core.agent import TRUNCATED, StreamSink, run_agent
from minimal.core.host import Host
from minimal.core.session import user_prompts
from minimal.extensions.registry import Registry, TurnInterrupted
from minimal.providers.anthropic import AnthropicProvider, is_adaptive, request_params
from minimal.providers.base import Reply, image_block
from minimal.providers.gemini import read_stream
from minimal.providers.openai import read_chunks
from minimal.ui import paste
from minimal.ui.tui.app import MinimalTui
from minimal.ui.tui.widgets import ThinkingBlock, ToolBlock, ToolDraft

from tests.test_composer import ComposerTestBase, text_reply

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20


def call(name, id="c1", **input):
    return {"type": "tool_use", "id": id, "name": name, "input": input}


def tool_reply(*calls, stop_reason="tool_use"):
    return Reply(content=list(calls), stop_reason=stop_reason)


class Recorder:
    """An ``on_text`` with the two hooks that records everything in order."""

    def __init__(self):
        self.seen = []

    def __call__(self, chunk):
        self.seen.append(("text", chunk))

    def thinking(self, chunk):
        self.seen.append(("thinking", chunk))

    def tool_input(self, call_id, name, chunk):
        self.seen.append(("tool", call_id, name, chunk))


class AnthropicWireTest(unittest.TestCase):
    """The provider on the real SDK, whose HTTP transport answers with a scripted event stream."""

    def provider(self, *blocks, stop_reason="tool_use"):
        self.requests = []

        def answer(request):
            self.requests.append(json.loads(request.content))
            usage = {"input_tokens": 1, "output_tokens": 1}
            events = [
                {
                    "type": "message_start",
                    "message": {
                        "id": "m", "type": "message", "role": "assistant", "model": "x", "content": [],
                        "stop_reason": None, "stop_sequence": None, "usage": usage,
                    },
                }
            ]  # fmt: skip
            for i, (start, *deltas) in enumerate(blocks):
                events.append({"type": "content_block_start", "index": i, "content_block": start})
                events += [{"type": "content_block_delta", "index": i, "delta": d} for d in deltas]
                events.append({"type": "content_block_stop", "index": i})
            events.append({"type": "message_delta", "delta": {"stop_reason": stop_reason}, "usage": usage})
            events.append({"type": "message_stop"})
            body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=body)

        client = anthropic.Anthropic(api_key="k", http_client=httpx2.Client(transport=httpx2.MockTransport(answer)))
        return AnthropicProvider(client)

    THOUGHT = (
        {"type": "thinking", "thinking": "", "signature": ""},
        {"type": "thinking_delta", "thinking": "Look "},
        {"type": "thinking_delta", "thinking": "first."},
        {"type": "signature_delta", "signature": "sig"},
    )
    TEXT = ({"type": "text", "text": ""}, {"type": "text_delta", "text": "Reading."})
    CALL = (
        {"type": "tool_use", "id": "t1", "name": "read", "input": {}},
        {"type": "input_json_delta", "partial_json": '{"path": '},
        {"type": "input_json_delta", "partial_json": '"a.py"}'},
    )
    TOOLS = [{"name": "read", "description": "d", "input_schema": {"type": "object"}}]

    def ask(self, provider, messages, model="claude-sonnet-5-5", system="s", tools=None, on_text=None, **options):
        return provider.stream(
            model=model, system=system, messages=messages, tools=self.TOOLS if tools is None else tools,
            on_text=on_text, options=options,
        )  # fmt: skip

    def history(self, provider):
        """One exchange that ended in a tool call, with the message the loop stores for the reply."""
        question = {"role": "user", "content": "q"}
        reply = self.ask(provider, [question])
        answer = {
            "role": "assistant",
            "content": reply.content,
            "provider_data": {"provider": provider.name, "data": reply.provider_data},
        }
        result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}]}
        return [question, answer, result]

    def sent_kinds(self):
        return [b["type"] for b in self.requests[-1]["messages"][1]["content"]]

    def test_reasoning_text_and_tool_input_arrive_in_order(self):
        seen = Recorder()
        reply = self.ask(self.provider(self.THOUGHT, self.TEXT, self.CALL), [{"role": "user", "content": "q"}], on_text=seen)
        self.assertEqual(
            seen.seen,
            [
                ("thinking", "Look "),
                ("thinking", "first."),
                ("text", "Reading."),
                ("tool", "t1", "read", ""),
                ("tool", "t1", "read", '{"path": '),
                ("tool", "t1", "read", '"a.py"}'),
            ],
        )
        self.assertEqual(reply.content[0], {"type": "thinking", "thinking": "Look first.", "signature": "sig"})
        self.assertEqual(reply.content[2]["input"], {"path": "a.py"})
        sent = self.requests[0]
        self.assertEqual(sent["thinking"], {"type": "adaptive", "display": "summarized"})
        self.assertTrue(sent["tools"][0]["eager_input_streaming"])
        self.assertNotIn("eager_input_streaming", self.TOOLS[0])

    def test_reasoning_goes_back_with_the_tool_results_and_after_the_session_is_read_again(self):
        provider = self.provider(self.THOUGHT, self.CALL)
        history = self.history(provider)
        self.ask(provider, history)
        self.assertEqual(self.sent_kinds(), ["thinking", "tool_use"])
        self.ask(provider, json.loads(json.dumps(history)))
        self.assertEqual(self.sent_kinds(), ["thinking", "tool_use"])

    def test_reasoning_stays_out_once_what_came_before_it_changed(self):
        provider = self.provider(self.THOUGHT, self.CALL)
        history = self.history(provider)
        summarised = [{"role": "user", "content": "summary"}, *history[1:]]
        another = copy.deepcopy(history)
        another[1]["provider_data"]["provider"] = "claude"
        for name, messages, request in (
            ("system", history, {"system": "s, and a mode"}),
            ("tools", history, {"tools": []}),
            ("an earlier message", summarised, {}),
            ("the provider", another, {}),
        ):
            with self.subTest(changed=name):
                self.ask(provider, messages, **request)
                self.assertEqual(self.sent_kinds(), ["tool_use"])
        self.ask(provider, history)  # as it was: valid again
        self.assertEqual(self.sent_kinds(), ["thinking", "tool_use"])

    def test_an_invalid_tool_call_is_an_error_the_loop_retries(self):
        broken = (self.CALL[0], {"type": "input_json_delta", "partial_json": '{"path": nope}'})
        with self.assertRaisesRegex(ConnectionError, "invalid tool call"):
            self.ask(self.provider(broken), [{"role": "user", "content": "q"}], on_text=Recorder())

    def test_a_reply_cut_by_the_context_window_counts_as_truncated(self):
        provider = self.provider(self.CALL, stop_reason="model_context_window_exceeded")
        self.assertEqual(self.ask(provider, [{"role": "user", "content": "q"}]).stop_reason, "max_tokens")


class AnthropicModelsTest(unittest.TestCase):
    def test_which_models_think_adaptively(self):
        for model in (
            "claude-sonnet-5-5", "claude-opus-5-6", "claude-haiku-5-5", "claude-fable-5-2", "claude-sonnet-5",
            "claude-opus-4-6", "claude-sonnet-4.6", "claude-opus-4-8", "anthropic.claude-opus-5-6", "claude-opus-6",
        ):  # fmt: skip
            self.assertTrue(is_adaptive(model), model)
        for model in (
            "claude-haiku-4-5", "claude-opus-4-5-20251101", "claude-sonnet-4-20250514", "claude-opus-4-1", "claude-opus-4",
            "claude-3-5-haiku-latest", "claude-2.1", "glm-5", "m",
        ):  # fmt: skip
            self.assertFalse(is_adaptive(model), model)

    def test_effort_is_sent_the_way_each_model_takes_it(self):
        high = {"reasoning_effort": "high", "temperature": 0.3}
        adaptive = {"type": "adaptive", "display": "summarized"}
        for model in ("claude-sonnet-5-5", "claude-opus-4-6", "claude-opus-4-8"):
            self.assertEqual(
                request_params(model, high), {"max_tokens": 64_000, "thinking": adaptive, "output_config": {"effort": "high"}}
            )
        self.assertEqual(
            request_params("claude-haiku-4-5", high),
            {"max_tokens": 48_000, "thinking": {"type": "enabled", "budget_tokens": 16_000}},
        )

    def test_without_effort_only_the_models_that_always_think_are_told_how_to_show_it(self):
        warm = {"temperature": 0.3}
        self.assertEqual(
            request_params("claude-opus-5-6", warm),
            {"max_tokens": 64_000, "thinking": {"type": "adaptive", "display": "summarized"}},
        )
        self.assertEqual(request_params("claude-opus-4-8", warm), {"max_tokens": 64_000})
        self.assertEqual(request_params("claude-opus-4-6", warm), {"max_tokens": 64_000, "temperature": 0.3})
        self.assertEqual(request_params("claude-haiku-4-5", warm), {"max_tokens": 32_000, "temperature": 0.3})
        self.assertEqual(request_params("claude-3-5-haiku-latest", {}), {"max_tokens": 8192})
        self.assertEqual(request_params("claude-opus-5-6", {"max_tokens": 500})["max_tokens"], 500)


class OtherProvidersTest(unittest.TestCase):
    def test_openai_streams_reasoning_and_tool_input(self):
        def chunk(**delta):
            fields = {"content": None, "tool_calls": None, **delta}
            return NS(choices=[NS(delta=NS(**fields), finish_reason=None)], usage=None)

        seen = Recorder()
        read_chunks(
            [
                chunk(reasoning_content="hmm"),
                chunk(tool_calls=[NS(index=0, id="c1", function=NS(name="read", arguments='{"pa'))]),
                chunk(tool_calls=[NS(index=0, id=None, function=NS(name=None, arguments='th": "x"}'))]),
            ],
            seen,
        )
        self.assertEqual(seen.seen, [("thinking", "hmm"), ("tool", "c1", "read", '{"pa'), ("tool", "c1", "read", 'th": "x"}')])

    def test_gemini_streams_thoughts_and_tool_input(self):
        def dump(**fields):
            return NS(**fields, model_dump=lambda mode: dict(fields))

        seen = Recorder()
        read_stream(
            [
                NS(event_type="interaction.created"),
                NS(event_type="step.start", index=0, step=dump(type="thought")),
                NS(event_type="step.delta", index=0, delta=NS(type="thought_summary", content=dump(type="text", text="hmm"))),
                NS(event_type="step.start", index=1, step=dump(type="function_call", id="c1", name="read")),
                NS(event_type="step.delta", index=1, delta=NS(type="arguments_delta", arguments='{"path": "x"}')),
            ],
            seen,
        )
        self.assertEqual(seen.seen, [("thinking", "hmm"), ("tool", "c1", "read", ""), ("tool", "c1", "read", '{"path": "x"}')])


class LoopTest(unittest.TestCase):
    def run_loop(self, replies, steer, registry=None):
        registry = registry or Registry()
        registry.register_tool("look", lambda input, ctx: "seen")
        requests = []

        class Provider:
            name = "fake"

            def stream(self, **kw):
                requests.append(copy.deepcopy(kw["messages"]))
                return replies.pop(0)

        messages = [{"role": "user", "content": "go"}]
        run_agent(
            provider=Provider(), model="m", system="", messages=messages, registry=registry, ctx=NS(cwd="."), steer=steer
        )
        return requests, messages

    def test_what_the_user_says_meanwhile_follows_the_results(self):
        said = [[{"type": "text", "text": "not that file"}], []]
        requests, _ = self.run_loop([tool_reply(call("look")), tool_reply(call("look", "c2")), text_reply("ok")], lambda: said.pop(0))
        self.assertEqual([b["type"] for b in requests[1][-1]["content"]], ["tool_result", "text"])
        self.assertEqual([b["type"] for b in requests[2][-1]["content"]], ["tool_result"])

    def test_it_also_follows_calls_the_output_limit_cut_off(self):
        said = [[{"type": "text", "text": "smaller"}]]
        requests, _ = self.run_loop([tool_reply(call("look"), stop_reason="max_tokens"), text_reply("ok")], lambda: said.pop(0))
        result, text = requests[1][-1]["content"]
        self.assertIn(TRUNCATED, result["content"])
        self.assertEqual(text["text"], "smaller")

    def test_a_message_sent_mid_turn_does_not_count_as_a_turn_to_go_back_to(self):
        _, messages = self.run_loop([tool_reply(call("look")), text_reply("ok")], lambda: [{"type": "text", "text": "hey"}])
        self.assertEqual(user_prompts(messages), [0])

    def test_an_interrupt_stops_the_model_while_it_thinks_or_writes_a_call(self):
        def stop():
            raise TurnInterrupted("stop")

        sink = StreamSink(stop)
        for feed in (lambda: sink("x"), lambda: sink.thinking(""), lambda: sink.tool_input("c", "write", "{")):
            with self.assertRaises(TurnInterrupted):
                feed()


class PictureTest(ComposerTestBase):
    def test_a_mentioned_picture_is_attached_and_a_huge_or_outside_one_is_not(self):
        (self.cwd / "shot.png").write_bytes(PNG)
        (self.tmp / "secret.png").write_bytes(PNG)
        found = mentions.expand_mentions("see @shot.png and @../secret.png", str(self.cwd))
        self.assertEqual(found.content(), [{"type": "text", "text": found.text}, image_block(PNG, "image/png")])
        self.assertEqual(found.text, "see @shot.png and @../secret.png")
        self.assertIn("outside the working directory", found.notices[0])
        with mock.patch.object(mentions, "IMAGE_MAX_BYTES", 10):
            found = mentions.expand_mentions("see @shot.png", str(self.cwd))
        self.assertEqual(found.images, [])
        self.assertIn("picture over", found.notices[0])

    def test_a_dropped_file_is_recognised_however_the_terminal_writes_its_path(self):
        file = self.tmp / "my shot.png"
        file.write_bytes(PNG)
        escaped = str(file).replace(" ", "\\ ")
        for text in (escaped, f"'{file}'", f'"{file}"\n', "file://" + str(file).replace(" ", "%20")):
            self.assertEqual(paste.dropped_picture(text), PNG, text)
        (self.tmp / "notes.txt").write_text("hello")
        for text in ("shot.png", str(self.tmp / "notes.txt"), str(self.tmp / "gone.png"), f"{escaped} {escaped}", "/a 'b", "hi"):
            self.assertIsNone(paste.dropped_picture(text), text)

    def test_the_clipboard_is_read_with_the_tool_there_is(self):
        folder = self.tmp / "bin"
        folder.mkdir()
        for name, output in (
            ("osascript", f"printf '\\302\\253data PNGf{PNG.hex().upper()}\\302\\273\\n'"),
            ("wl-paste", "cat " + str(self.tmp / "clip.png")),
        ):
            (self.tmp / "clip.png").write_bytes(PNG)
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

    async def test_a_pasted_picture_is_a_mark_in_the_prompt_and_an_image_in_the_message(self):
        self.build(text_reply("a red dot"))
        app = MinimalTui(Host(self.core))
        file = self.tmp / "dot.png"
        file.write_bytes(PNG)
        async with app.run_test() as pilot:
            await self.type(pilot, "look ")
            app.post_message(events.Paste(str(file)))
            await self.wait_until(pilot, lambda: "[image 1]" in self.composer(app).text)
            with mock.patch("minimal.ui.tui.composer.clipboard_picture", return_value=PNG + b"2"):
                await pilot.press("ctrl+v")
                await self.wait_until(pilot, lambda: "[image 2]" in self.composer(app).text)
            self.assertEqual(self.composer(app).text, "look [image 1] [image 2] ")
            await pilot.press("enter")
            await self.wait_until(pilot, lambda: len(self.core.messages) == 2 and not app.busy)
            self.assertEqual(self.users(app), ["look [image 1] [image 2]"])
            self.assertIn("attached image 1 [image: image/png, 28 bytes]", self.outputs(app)[0])
        text, first, second = self.core.messages[0]["content"]
        self.assertEqual(text, {"type": "text", "text": "look [image 1] [image 2]"})
        self.assertEqual((first, second), (image_block(PNG, "image/png"), image_block(PNG + b"2", "image/png")))
        again = MinimalTui(Host(self.core))  # resumed: the picture is named, the text is there
        async with again.run_test():
            self.assertEqual(self.users(again), ["look [image 1] [image 2]"])
            self.assertEqual(len([o for o in self.outputs(again) if o.startswith("attached [image:")]), 2)


class LiveProvider:
    """Each reply is a function of ``on_text`` that streams and returns the :class:`Reply`."""

    name = "fake"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def stream(self, **kw):
        self.requests.append(copy.deepcopy(kw["messages"]))
        return self.replies.pop(0)(kw["on_text"])


class LiveTranscriptTest(ComposerTestBase):
    def start(self, *replies):
        self.build()
        self.core.auto_approve = True
        self.core.provider = LiveProvider(*replies)
        return MinimalTui(Host(self.core))

    def gate(self):
        """An event a reply waits for, set when the test ends however it ends."""
        event = threading.Event()
        self.addCleanup(event.set)
        return event

    def kinds(self, app):
        wanted = (Markdown, ThinkingBlock, ToolBlock, ToolDraft)
        return [type(b).__name__ for b in app.query_one("#transcript").children if isinstance(b, wanted)]

    async def test_reasoning_shows_while_it_arrives_and_collapses_when_the_answer_starts(self):
        thought, answer = self.gate(), self.gate()

        def reply(on_text):
            on_text.thinking("Compare ")
            on_text.thinking("both orders.")
            thought.wait(10)
            on_text("Discount first.")
            answer.wait(10)
            content = [
                {"type": "thinking", "thinking": "Compare both orders.", "signature": "s"},
                {"type": "text", "text": "Discount first."},
            ]
            return Reply(content=content, stop_reason="end_turn")

        app = self.start(reply)
        async with app.run_test() as pilot:
            await self.type(pilot, "q")
            await pilot.press("enter")
            await self.wait_until(pilot, lambda: app.query(ThinkingBlock) and "both orders." in str(app.query_one(ThinkingBlock).render()))
            thought.set()
            await self.wait_until(pilot, lambda: len(app.query(Markdown)) == 1)
            block = app.query_one(ThinkingBlock)
            self.assertEqual(str(block.render()), "▸ Thinking · 3 words")
            answer.set()
            await self.wait_until(pilot, lambda: not app.busy)
            await pilot.pause()  # the click goes to where the block is once the answer is laid out
            await pilot.click(ThinkingBlock)
            self.assertIn("Compare both orders.", str(block.render()))
            self.assertEqual(self.kinds(app), ["ThinkingBlock", "TranscriptMarkdown"])
        again = MinimalTui(Host(self.core))
        async with again.run_test():
            self.assertEqual(self.kinds(again), ["ThinkingBlock", "TranscriptMarkdown"])

    async def test_a_call_shows_while_it_is_written_and_its_block_takes_the_place(self):
        written = self.gate()
        content = "line\n" * 30
        calls = [call("write", "w1", path="a/b.py", content=content), call("glob", "g1", pattern="*.nope")]

        def reply(on_text):
            on_text("Writing.")
            text = json.dumps(calls[0]["input"])
            on_text.tool_input("w1", "write", "")
            for i in range(0, len(text), 7):
                on_text.tool_input("w1", "write", text[i : i + 7])
            on_text.tool_input("g1", "glob", '{"pattern": "*.nope"}')
            written.wait(10)
            return Reply(content=[{"type": "text", "text": "Writing."}, *calls], stop_reason="tool_use")

        app = self.start(reply, lambda on_text: on_text("Done.") or text_reply("Done."))
        async with app.run_test() as pilot:
            await self.type(pilot, "q")
            await pilot.press("enter")
            await self.wait_until(pilot, lambda: len(app.query(ToolDraft)) == 2)
            await self.wait_until(pilot, lambda: "30 lines" in str(app.query(ToolDraft).first().render()))
            self.assertIn("write a/b.py", str(app.query(ToolDraft).first().render()))
            self.assertFalse((self.cwd / "a").exists())
            written.set()
            await self.wait_until(pilot, lambda: not app.busy)
            await pilot.pause(0.1)
            self.assertEqual(self.kinds(app), ["TranscriptMarkdown", "ToolBlock", "ToolBlock", "TranscriptMarkdown"])
            self.assertEqual([b.call["id"] for b in app.query(ToolBlock)], ["w1", "g1"])
        self.assertEqual((self.cwd / "a/b.py").read_text(), content)

    async def test_a_call_that_never_runs_does_not_stay_on_screen(self):
        def cut(on_text):
            on_text.tool_input("w1", "write", '{"path": "a.py", "content": "x')
            return tool_reply(call("write", "w1"), stop_reason="max_tokens")

        def failed(on_text):
            on_text.tool_input("w2", "write", "{")
            raise ValueError("bad request")

        app = self.start(cut, failed)
        async with app.run_test() as pilot:
            await self.type(pilot, "q")
            await pilot.press("enter")
            await self.wait_until(pilot, lambda: len(self.core.provider.requests) == 2 and not app.busy)
            await pilot.pause(0.1)
            self.assertEqual(self.kinds(app), [])

    async def test_a_message_sent_while_tools_run_reaches_the_model_in_the_same_turn(self):
        running, go_on = threading.Event(), self.gate()
        (self.cwd / "a.txt").write_text("CONTENT")

        def slow(input, ctx):
            running.set()
            go_on.wait(10)
            return "done"

        app = self.start(
            lambda on_text: tool_reply(call("slow")),
            lambda on_text: on_text("As you say.") or text_reply("As you say."),
        )
        self.core.registry.register_tool("slow", slow)
        async with app.run_test() as pilot:
            await self.type(pilot, "q")
            await pilot.press("enter")
            await self.wait_until(pilot, running.is_set)
            self.composer(app).set_text("use @a.txt")
            await pilot.press("enter")
            self.assertTrue(app.query_one("#queued").has_class("-open"))
            go_on.set()
            await self.wait_until(pilot, lambda: not app.busy)
            self.assertFalse(app.query_one("#queued").has_class("-open"))
            self.assertEqual(self.users(app), ["q", "use @a.txt"])
            self.assertIn("attached a.txt (7 characters)", self.outputs(app))
        self.assertEqual(len(self.core.provider.requests), 2)
        result, said = self.core.messages[2]["content"]
        self.assertEqual((result["type"], result["content"]), ("tool_result", "done"))
        self.assertIn("CONTENT", said["text"])
        again = MinimalTui(Host(self.core))
        async with again.run_test():
            self.assertEqual(self.users(again), ["q", "use @a.txt"])


class CrashedTurnTest(ComposerTestBase):
    def test_a_turn_cut_by_a_crash_after_a_message_mid_turn_is_still_closed(self):
        self.build(text_reply("ok"))
        self.core.messages.extend(
            [
                {"role": "user", "content": "q"},
                {"role": "assistant", "content": [call("look")]},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "c1", "content": "x", "is_error": False},
                    {"type": "text", "text": "hey"},
                ]},
            ]
        )  # fmt: skip
        self.core.frontend.text = lambda chunk: None
        self.core.run_turn("again")
        self.assertEqual([m["role"] for m in self.core.messages[2:]], ["user", "assistant", "user", "assistant"])


if __name__ == "__main__":
    unittest.main()
