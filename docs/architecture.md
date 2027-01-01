# Architecture

```mermaid
flowchart LR
  cli[cli.main] --> app[App]
  cli --> tui["ui/tui: Textual"] --> host[Host]
  host --> commands[App.run_command]
  host --> turn[App.run_turn]
  turn --> agent[agent.run_agent]
  agent --> provider{Provider}
  provider --> anthropic[(Anthropic API)]
  provider --> gemini[(Gemini API)]
  provider --> openai[(OpenAI-compatible API)]
  agent --> exec[execute_tool_call] --> guard["tool_call handlers: veto, fail closed"] --> perms["permission rules: deny, allow"] --> confirm[user confirmation] --> registry[Registry]
  registry --> tools[built-in tools]
  registry --> ext[extensions]
  app --> reload[App.reload_extensions] --> trust["settings layers; project extensions and settings trusted?<br/>(~/.minimal/trusted.json, /trust)"] --> registry
  turn --> session[Session.save]
```

**One user turn.** `App.run_turn` appends the user message and calls `run_agent`. The loop asks the current provider for a reply; `before_request` handlers may change what one request sends (a summary instead of a long history, say), and a failed request goes to `provider_error` handlers, which may retry it or switch provider (with no handler verdict a transient error is retried, `retry.max_attempts`). If the reply calls tools, each call goes through `tool_call` handlers (which can veto it; one that raises blocks it), permission rules (a deny fails the call, an allow skips the question), user confirmation, the tool itself, and `tool_result` handlers (which can rewrite the output). The calls of one reply run one by one, except that consecutive calls to tools marked `read_only` (`read`, `grep`, `glob`) run concurrently (`tools.max_parallel`, default 4), checked and answered in order. The results go back to the model, and this repeats until it answers without tools (`agent.max_turns` requests at most, default 50). If a turn fails or is interrupted before the model replied, it is dropped from the history; after that, it is kept, with the finished tool results, an error for each call not finished and a closing `[turn interrupted: …]` note. A reply cut off by the output token limit never runs its tool calls: each gets an error asking for smaller steps. The session file is appended to after every turn.

**Interface.** The terminal UI (`ui/tui/`, Textual) drives minimal through a `Host` (`core/host.py`): send a message, run a command, interrupt, read the status and what extensions add to the interface; it shows minimal through a `Frontend` (`core/app.py`) that it attaches to the host. `cli.py` imports Textual only when the UI opens, and `import minimal.api` loads no UI toolkit. `ConsoleFrontend` (plain stdout) is what an `App` uses before the UI attaches and what `/setup` and `/login` use while the UI is suspended.

**History.** Stored in one provider-neutral format shaped like the Anthropic Messages API (see `providers/base.py`). Each provider converts it to its own API on every request. When a provider must replay its own replies exactly (Gemini's thought signatures), it keeps that data in the message's `provider_data`; other providers ignore it. Besides text and tool blocks it holds `image` blocks (in user messages and tool results: `read` returns a PNG, JPEG, GIF or WebP file as one) and `thinking` blocks (the model's reasoning, where a provider shows it). Assistant messages also record the request's token `usage` when the provider reports it, which is where the status line's context size comes from. Requests to Anthropic use prompt caching, so the unchanged start of the history is not paid for again.

<details>
<summary><b>Project layout</b></summary>

```
src/minimal/         packages from the bottom up; each imports only from the ones above it
  config.py          layered settings (settings.json global/project/local), API keys, trust records
  glyphs.py          the symbols the UI draws with (minimal.api.theme)
  providers/
    base.py          Provider interface, Reply, Usage, canonical message format
    anthropic.py     Claude via the Anthropic Messages API (API key)
    gemini.py        Gemini via the Google Interactions API
    openai.py        OpenAI-compatible servers via the Chat Completions API
  bundled/           first-party extensions shipped inside minimal, loaded like any other (marketplace_tools: ext_search, ext_install, ext_publish)
  extensions/
    registry.py      internal Registry, Tool, Command, WidgetSpec: tools, commands, providers, hooks, widgets, themes, logo
    facade.py        Extension: what an extension's register(minimal) receives (decorators, declare_settings)
    metadata.py      reads docstring, __version__, __api__ and __dependencies__ without running the code; API version checks
    loader.py        finds extension files and package folders, imports them and calls their register(minimal)
    audit.py         static scan of extension source for /trust: what a file can do
    marketplace.py   git-based marketplaces: list, search, install, publish, `minimal ext check` (~/.minimal/marketplace cache)
  tools/
    common.py        output clipping, which paths are read without asking
    files.py         read, write, edit
    shell.py         bash
    search.py        grep, glob
    reload.py        reload_extensions
    builtin.py       the list of built-in tools
  core/
    agent.py         agent loop (model → tools → model …)
    app.py           App: runtime state, settings, provider switching, system prompt, one user turn, extension reload, Frontend
    host.py          Host: what the terminal UI drives minimal with
    layout.py        the UI layout and key map: what extensions registered plus the user's ui.* settings
    context.py       Context and UI: the ctx extensions receive
    permissions.py   permission rules: allow/deny matching for tool calls
    session.py       JSONL sessions (~/.minimal/sessions)
    history.py       the project's prompt history (Up/Down in the composer)
    mentions.py      @file mentions: project files to complete, files attached to a message
    prompt.md        packaged base prompt
    extending.md     the guide to writing extensions, read by the model on demand
  ui/
    commands.py      slash commands (/help, /provider, /reload, /settings, /trust, /ext, …)
    headless.py      minimal -p: one prompt without the interface
    paste.py         pictures pasted or dropped into the prompt
    setup.py         onboarding wizard: provider, login or API key, model
    export.py        /copy and /export: assistant texts, the session as Markdown, the clipboard tools
    tui/             the Textual terminal UI: app (MinimalTui, run_tui), composer (prompt, history, completion), palette, widgets, dialogs, markdown, theme
  cli.py             option parsing, entry point, `minimal ext check`
  api.py             the only module extensions import from: Extension, Context, event types, glyphs, …
extensions/
  example.py         example extension (tool, command, guardrail with a setting, prompt note, sidebar panel, key)
scripts/logo.py      standalone image -> header-logo extension converter (`uv run scripts/logo.py IMAGE`; not in the wheel)
tests/               unittest suite (see Development)
```

</details>

## Adding a provider

A provider is a class with a `name` and a `stream(*, model, system, messages, tools, on_text, options=None) -> Reply` method (see `providers/base.py`). `options` holds request options such as `max_tokens`, `temperature` and `reasoning_effort`; minimal passes it only when one is set, and a provider ignores keys it does not know:

1. Convert the canonical `messages` and `tools` to the API's request format.
2. Stream the response, calling `on_text(chunk)` for text as it arrives, and if the API streams them `stream_hook(on_text, "thinking")(chunk)` for reasoning and `stream_hook(on_text, "tool_input")(call_id, name, chunk)` for the JSON of a tool call.
3. Return `Reply(content=[text/tool_use blocks, and thinking blocks if the model's reasoning is shown], stop_reason="tool_use" | "end_turn" | ..., provider_data=...)`.

Register it as a built-in in `providers/__init__.py` (`BUILTIN_PROVIDERS`), or from an extension with `minimal.register_provider(...)` or `minimal.add_provider(spec)`; a provider that signs in instead of using a key sets `ProviderSpec.login`, `logout` and `account` (`minimal --login`, `/login` and setup use them), and one whose SDK is optional sets `sdk` and `install`. `providers/gemini.py` is a complete example, including the history conversion.
