"""What a user sees while a turn runs: reasoning, text and tool calls as the model writes them, and progress; and what
feeds it: the providers' streams and the loop. The Anthropic requests go through the real SDK to a fake transport."""

from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace as NS
from typing import Any

import anthropic
import httpx2

from minimal.core.agent import TRUNCATED, StreamSink, run_agent
from minimal.core.session import user_prompts
from minimal.extensions.registry import Registry, TurnInterrupted
from minimal.providers.anthropic import AnthropicProvider, is_adaptive, request_params
from minimal.providers.base import Reply
from minimal.providers.gemini import read_stream
from minimal.providers.openai import read_chunks

from tests.bridge_base import BridgeBase, Interface, Scripted, call, says, text


def text_reply(value):
    return Reply(content=[text(value)], stop_reason="end_turn")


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
        provider = self.provider(self.THOUGHT, self.TEXT, self.CALL)
        reply = self.ask(provider, [{"role": "user", "content": "q"}], on_text=seen)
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
            "claude-haiku-4-5", "claude-opus-4-5-20251101", "claude-sonnet-4-20250514", "claude-opus-4-1",
            "claude-opus-4", "claude-3-5-haiku-latest", "claude-2.1", "glm-5", "m",
        ):  # fmt: skip
            self.assertFalse(is_adaptive(model), model)

    def test_effort_is_sent_the_way_each_model_takes_it(self):
        high = {"reasoning_effort": "high", "temperature": 0.3}
        adaptive = {"type": "adaptive", "display": "summarized"}
        for model in ("claude-sonnet-5-5", "claude-opus-4-6", "claude-opus-4-8"):
            self.assertEqual(
                request_params(model, high),
                {"max_tokens": 64_000, "thinking": adaptive, "output_config": {"effort": "high"}},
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
        self.assertEqual(
            seen.seen, [("thinking", "hmm"), ("tool", "c1", "read", '{"pa'), ("tool", "c1", "read", 'th": "x"}')]
        )

    def test_gemini_streams_thoughts_and_tool_input(self):
        def dump(**fields):
            return NS(**fields, model_dump=lambda mode: dict(fields))

        seen = Recorder()
        thought = dump(type="text", text="hmm")
        read_stream(
            [
                NS(event_type="interaction.created"),
                NS(event_type="step.start", index=0, step=dump(type="thought")),
                NS(event_type="step.delta", index=0, delta=NS(type="thought_summary", content=thought)),
                NS(event_type="step.start", index=1, step=dump(type="function_call", id="c1", name="read")),
                NS(event_type="step.delta", index=1, delta=NS(type="arguments_delta", arguments='{"path": "x"}')),
            ],
            seen,
        )
        self.assertEqual(
            seen.seen, [("thinking", "hmm"), ("tool", "c1", "read", ""), ("tool", "c1", "read", '{"path": "x"}')]
        )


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
            provider=Provider(),
            model="m",
            system="",
            messages=messages,
            registry=registry,
            ctx=NS(cwd="."),
            steer=steer,
        )
        return requests, messages

    def test_what_the_user_says_meanwhile_follows_the_results(self):
        said = [[{"type": "text", "text": "not that file"}], []]
        replies = [tool_reply(call("c1", "look")), tool_reply(call("c2", "look")), text_reply("ok")]
        requests, _ = self.run_loop(replies, lambda: said.pop(0))
        self.assertEqual([b["type"] for b in requests[1][-1]["content"]], ["tool_result", "text"])
        self.assertEqual([b["type"] for b in requests[2][-1]["content"]], ["tool_result"])

    def test_it_also_follows_calls_the_output_limit_cut_off(self):
        said = [[{"type": "text", "text": "smaller"}]]
        replies = [tool_reply(call("c1", "look"), stop_reason="max_tokens"), text_reply("ok")]
        requests, _ = self.run_loop(replies, lambda: said.pop(0))
        result, text = requests[1][-1]["content"]
        self.assertIn(TRUNCATED, result["content"])
        self.assertEqual(text["text"], "smaller")

    def test_a_message_sent_mid_turn_does_not_count_as_a_turn_to_go_back_to(self):
        replies = [tool_reply(call("c1", "look")), text_reply("ok")]
        _, messages = self.run_loop(replies, lambda: [text("hey")])
        self.assertEqual(user_prompts(messages), [0])

    def test_an_interrupt_stops_the_model_while_it_thinks_or_writes_a_call(self):
        def stop():
            raise TurnInterrupted("stop")

        sink = StreamSink(stop)
        for feed in (lambda: sink("x"), lambda: sink.thinking(""), lambda: sink.tool_input("c", "write", "{")):
            with self.assertRaises(TurnInterrupted):
                feed()


class LiveTurnTest(BridgeBase):
    @staticmethod
    def titles(ui: Interface, state: str) -> list[str]:
        """The headings tool calls were drawn with in ``state``, in order."""
        puts = [m["block"] for m in ui.seen if m["type"] == "block.put"]
        return ["".join(piece for piece, _ in b["title"]) for b in puts if b["kind"] == "tool" and b["state"] == state]

    def test_reasoning_arrives_in_pieces_and_is_complete_before_the_answer_starts(self) -> None:
        def reply(on_text: Any) -> list[dict]:
            on_text.thinking("Compare ")
            on_text.thinking("both orders.")
            on_text("Discount ")
            on_text("first.")
            return [{"type": "thinking", "thinking": "Compare both orders.", "signature": "s"}, text("Discount first.")]

        ui = self.start(reply)
        start = len(ui.seen)
        ui.run("q")
        steps = []
        for m in ui.seen[start:]:
            if m["type"] == "block.put":
                steps.append((m["block"]["kind"], m["block"]["text"]))
            elif m["type"] in ("block.append", "block.done"):
                steps.append((m["type"], m.get("text")))
        self.assertEqual(
            [
                ("user", "q"),
                ("thinking", "Compare "),
                ("block.append", "both orders."),
                ("block.done", None),
                ("text", "Discount "),
                ("block.append", "first."),
                ("block.done", None),
            ],
            steps,
        )
        again = self.start(messages=self.app.messages)
        for shown in (ui, again):
            self.assertEqual(
                [("thinking", "Compare both orders.", True), ("text", "Discount first.", True)],
                [(b["kind"], b["text"], b["done"]) for b in shown.blocks()[1:]],
            )

    def test_calls_show_their_file_and_size_while_they_are_written_and_run_in_the_same_place(self) -> None:
        content = "line\n" * 30
        calls = [call("w", "write", path="a/b.py", content=content), call("g", "glob", pattern="*.nope")]

        def reply(on_text: Any) -> list[dict]:
            on_text("Writing.")
            written = json.dumps(calls[0]["input"])
            on_text.tool_input("w", "write", "")
            for i in range(0, len(written), 7):  # cuts the path and the escapes of the newlines anywhere
                on_text.tool_input("w", "write", written[i : i + 7])
            on_text.tool_input("g", "glob", '{"pattern": "*.nope"}')
            self.assertFalse((self.cwd / "a").exists())
            return [text("Writing."), *calls]

        ui = self.start(reply, says("Done."))
        ui.run("q")
        writing = self.titles(ui, "writing")
        self.assertEqual("write …", writing[0])
        self.assertEqual(["write a/b.py … 30 lines", "glob … 21 characters"], writing[-2:])
        blocks = ui.blocks()
        self.assertEqual(["user", "text", "tool", "tool", "text"], [b["kind"] for b in blocks])
        self.assertEqual([("write", "ok"), ("glob", "ok")], [(b["name"], b["state"]) for b in blocks[2:4]])
        self.assertEqual(content, (self.cwd / "a/b.py").read_text())

    def test_a_call_the_output_limit_cut_off_goes_away_when_the_model_is_asked_again(self) -> None:
        class CutOnce(Scripted):
            def stream(self, **kw: Any) -> Reply:
                reply = super().stream(**kw)
                return tool_reply(*reply.content, stop_reason="max_tokens") if len(self.requests) == 1 else reply

        def cut(on_text: Any) -> list[dict]:
            on_text.tool_input("w", "write", '{"path": "a.py", "content": "x')
            return [call("w", "write")]

        ui = self.start()
        self.app.provider = CutOnce(cut, says("smaller then"))
        ui.run("q")
        self.assertEqual(["write a.py … 30 characters"], self.titles(ui, "writing"))
        self.assertEqual(["user", "text"], [b["kind"] for b in ui.blocks()])

    def test_the_progress_of_a_tool_is_shown_until_its_call_ends(self) -> None:
        self.extension(
            "def register(minimal):\n"
            "    @minimal.tool()\n"
            "    def build(input, ctx):\n"
            "        'Build.'\n"
            "        ctx.progress('half way')\n"
            "        return 'built'\n"
        )
        ui = self.start(lambda _: [call("b", "build")], says("ok"))
        ui.send("submit", text="go")
        self.assertTrue(ui.until("activity", progress="half way")["busy"])
        self.assertTrue(ui.until("activity", progress=None)["busy"])
        ui.idle()

    def test_a_turn_cut_by_a_crash_after_a_message_mid_turn_is_still_closed(self) -> None:
        result = {"type": "tool_result", "tool_use_id": "c", "content": "x", "is_error": False}
        ui = self.start(
            says("ok"),
            messages=[
                {"role": "user", "content": "q"},
                {"role": "assistant", "content": [call("c", "look")]},
                {"role": "user", "content": [result, text("hey")]},
            ],
        )
        ui.run("again")
        self.assertEqual(["user", "assistant", "user", "assistant"], [m["role"] for m in self.app.messages[2:]])


if __name__ == "__main__":
    unittest.main()
