"""Anthropic (Claude) provider, using the ``anthropic`` SDK.

The canonical message format is already the Anthropic one, so the conversion (:func:`to_request_messages`) is
dropping ``provider_data`` and ``usage`` (the API rejects unknown keys) and the ``thinking`` blocks the request
cannot carry.

Claude thinks in one of two ways (:func:`request_params`):

- **Adaptive** (Claude 4.6 and later, :func:`is_adaptive`): the model decides how much to think, and
  ``reasoning_effort`` (a request option) goes as ``output_config.effort``. From Claude 5 on it always thinks.
- **With a token budget** (earlier models, and other models behind ``ANTHROPIC_BASE_URL``): only when
  ``reasoning_effort`` is set, with :data:`THINKING_BUDGETS` ``[effort]``; left off when ``max_tokens`` is too small for
  the smallest budget.

An adaptive model wants its signed thinking back, and the newest ones reject a block if the system prompt, the tools or
any earlier message is not what it was when the model wrote it. In minimal all three change: a mode, a ``/reload``, a
compaction. So each reply keeps a fingerprint of the request that produced it (in its ``provider_data``), and its
thinking goes back only while the request still starts with exactly that.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from minimal.providers.base import ProviderSpec, Reply, TextCallback, Usage, stream_hook

MAX_TOKENS = 8192
"""Default output limit of a model that is not known to allow more."""

MAX_TOKENS_4_5 = 32_000
"""Default output limit of Claude 4.5, without the thinking budget (the models allow 64K)."""

MAX_TOKENS_ADAPTIVE = 64_000
"""Default output limit, thinking included, of the models with adaptive thinking (they allow 128K)."""

THINKING_BUDGETS = {"low": 1024, "medium": 4096, "high": 16000}
"""Extended-thinking token budget for each ``reasoning_effort``, on models without adaptive thinking."""

MIN_THINKING_BUDGET = 1024
"""The smallest ``budget_tokens`` the API accepts."""

_BUDGET_MODEL = re.compile(r"claude-(?:[123]\b|instant|(?:opus|sonnet|haiku)-4(?![-.][6-9](?!\d)))")
"""Claude models that think with a token budget."""

_4_6 = re.compile(r"-4[-.]6(?!\d)")
_4_7_OR_4_8 = re.compile(r"-4[-.][78](?!\d)")


def is_adaptive(model: str) -> bool:
    """Whether ``model`` is a Claude model with adaptive thinking; a Claude model newer than this table is."""
    return "claude-" in model and _BUDGET_MODEL.search(model) is None


def thinking_request(effort: object, limit: int | None, default: int = MAX_TOKENS) -> tuple[dict | None, int]:
    """The ``thinking`` parameter with a token budget for ``effort`` and the ``max_tokens`` to send, given the output
    limit ``limit`` asked for (``default`` if none was).

    Thinking tokens count toward ``max_tokens`` and the budget must stay below it. Without a limit of the user's, the
    budget comes on top of ``default``; with one, the budget is at most half of it. The parameter is ``None`` (no
    thinking) for an unknown ``effort`` or when half the limit is under :data:`MIN_THINKING_BUDGET`.
    """
    budget = THINKING_BUDGETS.get(effort) if isinstance(effort, str) else None
    if budget is None:
        return None, limit or default
    if limit is None:
        return {"type": "enabled", "budget_tokens": budget}, default + budget
    budget = min(budget, limit // 2)
    if budget < MIN_THINKING_BUDGET:
        return None, limit
    return {"type": "enabled", "budget_tokens": budget}, limit


def request_params(model: str, options: Mapping[str, Any]) -> dict[str, Any]:
    """``max_tokens``, ``thinking``, ``output_config`` and ``temperature`` of a request to ``model`` with these options.

    The API takes no ``temperature`` with thinking, nor at all from Claude 4.7 on: it is left out there.
    """
    effort, limit, temperature = (options.get(k) for k in ("reasoning_effort", "max_tokens", "temperature"))
    if not is_adaptive(model):
        known = "claude-" in model and re.search(r"-4[-.]5(?!\d)", model) is not None
        thinking, max_tokens = thinking_request(effort, limit, MAX_TOKENS_4_5 if known else MAX_TOKENS)
        params: dict[str, Any] = {"max_tokens": max_tokens}
        if thinking is not None:
            params["thinking"] = thinking
        elif temperature is not None:
            params["temperature"] = temperature
        return params
    params = {"max_tokens": limit or MAX_TOKENS_ADAPTIVE}
    asked = effort in THINKING_BUDGETS
    if asked:
        params["output_config"] = {"effort": effort}
    if asked or not (_4_6.search(model) or _4_7_OR_4_8.search(model)):  # 4.6 to 4.8 think only when asked to
        params["thinking"] = {"type": "adaptive", "display": "summarized"}  # the newest models hide the text otherwise
    elif temperature is not None and _4_6.search(model):
        params["temperature"] = temperature
    return params


def _without_thinking(content: list[dict]) -> list[dict]:
    return [b for b in content if b.get("type") not in ("thinking", "redacted_thinking")]


def _signed(content: list[dict]) -> list[dict]:
    """``content`` without the reasoning no Claude signed (another provider's)."""
    return [
        b
        for b in content
        if b.get("type") not in ("thinking", "redacted_thinking")
        or (b.get("signature") if b["type"] == "thinking" else b.get("data"))
    ]


def to_request_messages(messages: list[dict], thinking: bool) -> list[dict]:
    """The canonical history as Messages API messages, without modifying it.

    ``provider_data`` and ``usage`` are left out. Signed ``thinking`` and ``redacted_thinking`` blocks go only if
    ``thinking`` is true (the request has extended thinking on). A message left with no content is left out.
    """
    request = []
    for message in messages:
        content = message["content"]
        if isinstance(content, list):
            content = _signed(content) if thinking else _without_thinking(content)
            if not content:
                continue
        request.append({"role": message["role"], "content": content})
    return request


def to_bound_messages(messages: list[dict], provider: str, system: list[dict], tools: list[dict]) -> tuple[list[dict], str]:
    """Like :func:`to_request_messages` for an adaptive model: a reply's thinking goes back only if everything before
    the reply is what ``provider`` sent when the model wrote it.

    Returns:
        ``(messages, fingerprint)``: what to send, and the fingerprint of it to keep with the reply.
    """
    seen = hashlib.sha256(json.dumps([[b["text"] for b in system], tools]).encode())
    request = []
    for message in messages:
        content = message["content"]
        if isinstance(content, list):
            data = message.get("provider_data") or {}
            kept = data.get("data") if data.get("provider") == provider else None
            bound = isinstance(kept, dict) and kept.get("prefix") == seen.hexdigest()
            content = _signed(content) if bound else _without_thinking(content)
            if not content:
                continue
        sent = {"role": message["role"], "content": content}
        seen.update(json.dumps(sent).encode())
        request.append(sent)
    return request, seen.hexdigest()


def relay(events: Iterable[Any], on_text: TextCallback) -> None:
    """Hand the text, the thinking and the tool inputs of a stream to ``on_text`` and its hooks as they arrive."""
    thinking, tool_input = stream_hook(on_text, "thinking"), stream_hook(on_text, "tool_input")
    calls: dict[int, tuple[str, str]] = {}
    try:
        for event in events:
            if event.type == "content_block_start" and event.content_block.type == "tool_use":
                calls[event.index] = (event.content_block.id, event.content_block.name)
                tool_input(*calls[event.index], "")
            elif event.type == "content_block_delta":
                delta = event.delta
                if delta.type == "text_delta":
                    on_text(delta.text)
                elif delta.type == "thinking_delta":
                    thinking(delta.thinking)  # may be empty: the model thinks and shows nothing yet
                elif delta.type == "input_json_delta" and event.index in calls:
                    tool_input(*calls[event.index], delta.partial_json)
    except ValueError as e:
        # With eager_input_streaming nobody has checked the JSON yet. A new request is the cure: let the loop retry.
        if "tool parameter JSON" not in str(e):
            raise
        raise ConnectionError(f"the model wrote an invalid tool call: {str(e)[:200]}") from e


class AnthropicProvider:
    """Streams replies from the Anthropic Messages API.

    Credentials and endpoint come from the SDK's own environment variables
    (``ANTHROPIC_API_KEY``, ``ANTHROPIC_BASE_URL``). Every request asks for
    prompt caching, so the tools, the system prompt and the history sent again
    on the next request are read from the cache. The system prompt has a cache
    point of its own: a new session, or another agent with the same tools and
    prompt, reads that part although its history is another.

    ``client`` is made on first use: importing the SDK takes about half a second,
    which would otherwise delay the start of the interface.
    """

    name = "anthropic"
    identity: str | None = None
    """If set, sent as its own first system block (Claude subscription tokens require it)."""

    def __init__(self, client: Any = None) -> None:
        if client is not None:
            self.client = client

    def __getattr__(self, name: str) -> Any:
        """Make ``client`` the first time it is read."""
        if name != "client":
            raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")
        import anthropic

        self.client = anthropic.Anthropic()
        return self.client

    def list_models(self) -> list[str]:
        """Model ids the account can use, newest first, as reported by the API."""
        return [m.id for m in self.client.models.list(limit=100)]

    def stream(
        self,
        *,
        model: str,
        system: str,
        messages: list[dict],
        tools: list[dict],
        on_text: TextCallback | None,
        options: Mapping[str, Any] | None = None,
    ) -> Reply:
        params = request_params(model, options or {})
        adaptive = is_adaptive(model)
        blocks: list[dict] = [{"type": "text", "text": text} for text in (self.identity, system) if text]
        prefix = None
        if adaptive:
            # Without it the API holds each parameter back until it is complete: a long write would show nothing.
            tools = [{**tool, "eager_input_streaming": True} for tool in tools]
            request, prefix = to_bound_messages(messages, self.name, blocks, tools)
        else:
            request = to_request_messages(messages, "thinking" in params)
        if blocks:
            blocks[-1]["cache_control"] = {"type": "ephemeral"}
        with self.client.messages.stream(
            model=model,
            **params,
            system=blocks,
            messages=request,
            tools=tools,
            cache_control={"type": "ephemeral"},  # automatic: the cache point is the last cacheable block
        ) as stream:
            if on_text:
                relay(stream, on_text)
            message = stream.get_final_message()
        content = [block.model_dump(exclude_none=True) for block in message.content]
        usage = None
        u = getattr(message, "usage", None)
        if u is not None:
            # The API leaves cached tokens out of input_tokens; Usage.input_tokens is the whole prompt.
            read = u.cache_read_input_tokens or 0
            write = u.cache_creation_input_tokens or 0
            usage = Usage(
                input_tokens=u.input_tokens + read + write,
                output_tokens=u.output_tokens,
                cache_read_tokens=read,
                cache_write_tokens=write,
            )
        stop_reason = message.stop_reason or "end_turn"
        if stop_reason == "model_context_window_exceeded":
            stop_reason = "max_tokens"  # cut off just the same: its last tool call may be incomplete
        thought = any(b["type"] in ("thinking", "redacted_thinking") for b in content)
        data = {"prefix": prefix} if prefix is not None and thought else None
        return Reply(content=content, stop_reason=stop_reason, provider_data=data, usage=usage)


SPEC = ProviderSpec(
    name="anthropic",
    create=AnthropicProvider,
    default_model="claude-sonnet-5-5",
    env_keys=("ANTHROPIC_API_KEY",),
    description="Claude models via the Anthropic API",
)
